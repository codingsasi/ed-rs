"""Incremental translation, one feature slice at a time (MVP of ed).

    python -m llm.incremental --run run2              # slices 1a, 1b, 2, 3, 4
    python -m llm.incremental --run run2 --resume
    python -m llm.incremental --run run2 --dry-run    # write the first prompt, no model call

The crate starts as the contract: every function a todo!() stub. Each slice is
a small set of ed features. For a slice:

1. Find what to port: the C functions the slice's scripts run on the gcov
   build, and the `case` arms of exec_command they run, minus what is already
   ported.
2. Port, in order: carg_parser as one module (it is a self-contained library),
   then each module's state struct (its C `static` variables with their C
   initial values), then one function per request, callees before callers.
   exec_command is ported arm by arm: only the arms of the slice's commands;
   other commands fall into the default arm ("Unknown command") until a
   later slice adds them.
3. After every unit: `cargo check`. Errors go back to the model with
   `rustc --explain` for each code, up to --tries attempts. A unit that does
   not compile is reverted to its stub and recorded.
4. After the slice: build, then run the golden cases in scope (cases whose C
   functions and exec_command arms are all ported) and the slice's own
   scripts, compared with the C ed.
5. If fewer than --gate of them pass, the phase 3 repair loop (llm.repair,
   stage B) runs on them, limited to ported functions, for at most
   --repair-steps steps. Then the next slice starts.

Every prompt, reply, splice and build log is saved under llm/runs/<run>/.
No hand edits.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from harness.core import Case
from llm.repair import (CFILE, MODULES, Repair, c_coverage, c_functions, c_listing, executed_fns, feature,
                        feature_report, find_fn, items, load_case, rustc_explain)
from llm.translate import (C_SRC, CONTRACT, ORDER, ROOT, STATE_FIELDS, extract_rust, setup_crate, signatures,
                           static_vars)
from llm.translate import SYSTEM as MODULE_SYSTEM

P = "pipe"
SLICES = [
    ("1a", "start up: arguments, --help, --version, bad options", [
        (["--version"], b"", P), (["--help"], b"", P), (["-x"], b"", P), (["--bogus"], b"", P)]),
    ("1b", "open a file, print, =, quit", [
        (["-s", "test.txt"], b",p\n=\nq\n", P), (["test.txt"], b"q\n", P), (["-s", "nonexistent"], b"q\n", P),
        (["-s", "test.txt"], b"\n\n2\n=\nq\n", P), (["-s"], b"q\n", P)]),
    ("2", "line addresses, n, l", [
        (["-s", "test.txt"], b"2,4n\n.,+1l\n$-2p\n;p\n2\n3,1p\n100p\n,n\nq\n", P),
        (["-s", "test.txt"], b"5\n-2p\n+p\n$p\n1;+2p\nq\n", P)]),
    ("3", "edit: a, i, c, d, j", [
        (["-s", "test.txt"], b"2a\nnew line\n.\n1i\nfirst\n.\n3c\nchanged\n.\n4d\n1,2j\n,p\nQ\n", P),
        (["-s"], b"a\none\ntwo\nthree\n.\n2d\n,p\ni\nzero\n.\n,j\n,p\nQ\n", P)]),
    ("4", "save and quit: w, q, Q", [
        (["-s", "test.txt"], b"1d\nq\nw\nq\n", P), (["-s", "test.txt"], b"2d\nw out.txt\nQ\n", P),
        (["-s", "test.txt"], b"1d\nQ\n", P), (["test.txt"], b"1d\nwq\n", P),
        (["-s"], b"a\nx\ny\n.\nw new.txt\nq\n", P)]),
]

# Functional checks: short sessions that run ed-rs and compare only what shows
# the feature works (stdout and/or the files left behind) with the C ed.
# Error wording, stderr and exit status are not compared unless listed.
SMOKE = {
    "1a": [(["--version"], b"", P, ("stdout",)), (["--help"], b"", P, ("stdout",)),
           (["-x"], b"", P, ("exit",))],
    "1b": [(["-s", "test.txt"], b",p\nq\n", P, ("stdout",)), (["test.txt"], b"q\n", P, ("stdout",)),
           (["-s", "test.txt"], b"3p\n$p\n=\nq\n", P, ("stdout",))],
    "2": [(["-s", "test.txt"], b"2,4p\n$-1,$n\n1l\nq\n", P, ("stdout",))],
    "3": [(["-s", "test.txt"], b"2a\nnew\n.\n1d\n2c\nchanged\n.\n1,2j\n,p\nQ\n", P, ("stdout",)),
          (["-s"], b"a\nx\ny\n.\n1i\nw\n.\n,p\nQ\n", P, ("stdout",))],
    "4": [(["-s", "test.txt"], b"2d\nw out.txt\nq\n", P, ("files",)),
          (["-s"], b"a\nhello\n.\nw new.txt\nq\n", P, ("files",)),
          (["-s", "test.txt"], b"1d\nw\nq\n", P, ("files",))],
}

SKIP = {"resize_buffer"}       # the contract uses Vec
RUST_NAME = {"main": "ed_main"}
FREE_FNS = {"ed_main"}
# exec_command arms that share code: `e` falls through to `E`, `l` and `n` jump to `p`
ARM_MERGE = [{"e", "E"}, {"l", "n", "p"}]

SYSTEM = """You translate GNU ed 1.22 from C to Rust, one function at a time, into an existing crate. The Rust program must behave exactly like the C program: the same bytes on stdout and stderr, the same exit status and the same files written.

The crate's shared types are in ed.rs (fixed). Rules:
1. All state lives in `Ed`. Each C file's `static` variables are fields of its module's state struct, used as `self.<module>.<field>` (e.g. `self.buffer.<field>`). Never use `static mut`.
2. C functions are methods on Ed (`self.name(...)`), with exactly the contract signatures where a contract signature exists. The state structs have no methods. A C `static` function becomes a private method with the same name, unless told otherwise.
3. `line_node *` is `NodeId`, an index into `self.nodes`. Node 0 is the buffer head sentinel. The undo stack is `self.ustack`.
4. Text is bytes (Vec<u8>, &[u8]), never String except for error messages. Rust byte strings have no NUL terminator: do not add one.
5. `const char ** ibufpp` is `&mut Cursor`: `peek()` is `**ibufpp` (0 at the end), `bump()` is `*(*ibufpp)++`, `pos` is the offset.
6. Write output with std::io::Write on stdout/stderr. Use std::process::Command with "/bin/sh" "-c" for system()/popen(). There is no setjmp/longjmp (see check_signals). resize_buffer() is not needed: use Vec.
7. The only external crate is libc 0.2. Keep `unsafe` blocks small.
8. Functions not ported yet are `todo!()` stubs: call them normally. Translate the whole function you are given, with no placeholders or simplifications.

Answer in this format:
## Analysis
Reason step by step about the C code: what it does, which state it uses, and how each part maps to the crate.
## Code
One ```rust block with the complete function (inside `impl Ed { ... }` if it is a method). You may add new private helper functions, and you may include a changed state struct with its `impl Default` if the function needs new fields."""


def exec_arms(cfns) -> list[tuple[frozenset, int, int]]:
    """exec_command's `case` arms: (labels, first line, last line)."""
    c, a, b = cfns["exec_command"]
    lines = (C_SRC / c).read_text(encoding="latin-1").splitlines()
    starts = []
    for n in range(a, b + 1):
        l = lines[n - 1]
        if re.match(r"^    case ", l) or re.match(r"^    default\s*:", l):
            labels = re.findall(r"case '((?:\\.|[^']))'", l) or ["default"]
            empty = re.match(r"^\s*case '(?:\\.|[^'])'\s*:\s*$", l) is not None
            starts.append([n, labels, empty])
    end = next(n for n in range(starts[-1][0], b + 1) if re.match(r"^    \}", lines[n - 1]))
    groups, cur = [], None
    for i, (n, labels, empty) in enumerate(starts):
        if cur is None:
            cur = [set(labels), n]
        else:
            cur[0] |= set(labels)
        if not empty:
            nxt = starts[i + 1][0] if i + 1 < len(starts) else end
            groups.append([cur[0], cur[1], nxt - 1])
            cur = None
    for merge in ARM_MERGE:
        gs = [g for g in groups if g[0] & merge]
        if len(gs) > 1:
            groups = [g for g in groups if g not in gs] + [[set().union(*(g[0] for g in gs)),
                                                             min(g[1] for g in gs), max(g[2] for g in gs)]]
    return [(frozenset(g[0]), g[1], g[2]) for g in sorted(groups, key=lambda g: g[1])]


def arms_run(cov, cfns, arms) -> set[frozenset]:
    c = cfns["exec_command"][0]
    lc = cov.get(c, {})
    return {labels for labels, a, b in arms if any(lc.get(n, 0) > 0 for n in range(a, b + 1))}


def call_graph(cfns) -> dict[str, set[str]]:
    out = {}
    for f, (c, a, b) in cfns.items():
        body = "\n".join((C_SRC / c).read_text(encoding="latin-1").splitlines()[a - 1:b])
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
        out[f] = {g for g in re.findall(r"\b(\w+)\s*\(", body) if g in cfns and g != f}
    return out


def label_text(labels) -> str:
    return ", ".join(sorted(f"'{l}'" for l in labels if l != "default"))


class Incremental:
    def __init__(self, a):
        self.a = a
        self.r = Repair(a)
        self.dir = self.r.dir
        self.crate = self.r.crate
        self.cfns = c_functions()
        self.r.cfns = self.cfns
        self.arms = exec_arms(self.cfns)
        self.calls = call_graph(self.cfns)
        self.calls["main_loop"] = self.calls["main_loop"] | {"check_signals"}  # the contract's replacement for longjmp
        st = self.r.state
        st.setdefault("ported", [])        # C function names (and "module:carg_parser", "state:<module>")
        st.setdefault("arms", [])          # ported exec_command arms, as sorted label lists
        st.setdefault("failed", [])        # units that did not compile
        st.setdefault("slices", {})

    # -- helpers
    @property
    def state(self):
        return self.r.state

    def ported_arms(self) -> set[frozenset]:
        return {frozenset(x) for x in self.state["arms"]}

    def module_of(self, cfn: str) -> str:
        return CFILE_INV[self.cfns[cfn][0]]

    def rust_name(self, cfn: str) -> str:
        return RUST_NAME.get(cfn, cfn)

    def check(self) -> tuple[bool, list[dict]]:
        p = subprocess.run(["cargo", "check", "--message-format=json"], cwd=self.crate, capture_output=True,
                           text=True, timeout=900)
        errs = []
        for line in p.stdout.splitlines():
            try:
                j = json.loads(line)
            except json.JSONDecodeError:
                continue
            if j.get("reason") == "compiler-message" and j["message"]["level"] == "error":
                msg = j["message"]
                if msg["message"].startswith(("aborting due", "could not compile")):
                    continue
                prim = next((s for s in msg["spans"] if s["is_primary"]), msg["spans"][0] if msg["spans"] else None)
                errs.append({"code": (msg.get("code") or {}).get("code"), "message": msg["message"],
                             "file": prim["file_name"] if prim else None, "line": prim["line_start"] if prim else 0,
                             "rendered": msg["rendered"]})
        return p.returncode == 0, errs

    def case_needs(self) -> dict[str, dict]:
        """For every golden case: the C functions and exec_command arms it runs."""
        p = self.dir / "case-needs.json"
        if p.exists():
            return json.loads(p.read_text())
        print("== recording C functions and exec_command arms of every golden case", flush=True)
        out = {}
        for g in sorted((ROOT / "golden").glob("*.json")):
            case, _ = load_case(g.stem)
            cov = c_coverage(case)
            out[g.stem] = {"fns": sorted(executed_fns(cov, self.cfns)),
                           "arms": sorted(sorted(x) for x in arms_run(cov, self.cfns, self.arms))}
        p.write_text(json.dumps(out))
        return out

    def covered(self, fns: set[str]) -> bool:
        done = set(self.state["ported"])
        for f in fns:
            if f in SKIP:
                continue
            if self.cfns[f][0] == "carg_parser.c":
                if "module:carg_parser" not in done:
                    return False
            elif f not in done:
                return False
        return True

    def in_scope(self, needs: dict) -> list[str]:
        arms = self.ported_arms()
        return [n for n, d in needs.items()
                if self.covered(set(d["fns"])) and all(frozenset(x) in arms for x in d["arms"])]

    # -- units
    def plan(self, scripts) -> tuple[list[tuple], set[frozenset], set[str]]:
        fns, arms = set(), set()
        for args, stdin, mode in scripts:
            cov = c_coverage(Case("slice", args, stdin, mode))
            fns |= executed_fns(cov, self.cfns)
            arms |= arms_run(cov, self.cfns, self.arms)
        done = set(self.state["ported"])
        units = []
        if any(self.cfns[f][0] == "carg_parser.c" for f in fns) and "module:carg_parser" not in done:
            units.append(("module", "carg_parser"))
        todo = [f for f in fns if f not in done and f not in SKIP and self.cfns[f][0] != "carg_parser.c"]
        new_arms = arms - self.ported_arms()
        if new_arms and "exec_command" not in todo:
            todo.append("exec_command")  # re-port with the new arms
        for m in sorted({self.module_of(f) for f in todo}, key=MODULES.index):
            if f"state:{m}" not in done and STATE_FIELDS.get(m) and static_vars(CFILE[m]):
                units.append(("state", m))
        if "main_loop" in todo and "check_signals" not in done:
            todo.append("check_signals")
        # callees before callers
        order, seen = [], set()

        def visit(f, stack=()):
            if f in seen or f in stack:
                return
            for g in sorted(self.calls.get(f, ())):
                if g in todo:
                    visit(g, stack + (f,))
            seen.add(f)
            order.append(f)
        for f in sorted(todo, key=lambda f: (self.cfns[f][0], self.cfns[f][1]) if f in self.cfns else ("~", 0)):
            visit(f)
        units += [("fn", f) for f in order]
        return units, new_arms, fns

    def prompt_context(self, module: str, srcs: dict) -> str:
        return self.r.contract_block(module, srcs)

    def fn_prompt(self, cfn: str, srcs: dict, new_arms: set[frozenset]) -> tuple[str, str]:
        if cfn == "check_signals":
            module = "signal"
            cur = find_fn(srcs[module], "check_signals")
            return module, (self.prompt_context(module, srcs)
                            + f"\n## The whole C file signal.c\n```c\n{(C_SRC / 'signal.c').read_text(encoding='latin-1')}```\n"
                            + f"\n## The function to write: `check_signals` in src/signal.rs\n```rust\n{cur.text(srcs[module]) if cur else ''}\n```\n"
                            "It has no C counterpart. In C, the SIGINT and SIGHUP handlers run sigint_handler and "
                            "sighup_handler, which longjmp back to the main loop. In the crate, the signal handlers only "
                            "set flags, and check_signals does what the C handlers do, at a safe point. Write it from "
                            "its doc comment and the C handlers.")
        module = self.module_of(cfn)
        rname = self.rust_name(cfn)
        done = set(self.state["ported"])
        callees = sorted(self.calls.get(cfn, ()))
        ported_bodies, missing = [], []
        for g in callees:
            gm = self.module_of(g) if g in self.cfns else None
            gr = self.rust_name(g)
            it = next((find_fn(srcs[m], gr) for m in MODULES if find_fn(srcs[m], gr)), None)
            if g in done and it:
                src = srcs[next(m for m in MODULES if find_fn(srcs[m], gr))]
                head_txt = src[it.start:it.body_open]
                if it.in_impl and re.search(r"\(\s*&(mut\s+)?self", head_txt):
                    how = f"a method on Ed: call it as `self.{gr}(...)`"
                elif it.in_impl:
                    how = f"an associated function inside `{it.in_impl}` (no self): call it as `Self::{gr}(...)` or `Ed::{gr}(...)`"
                else:
                    how = f"a free function in src/{gm}.rs: call it as `{gr}(...)`" + (
                        f" (from another module: `crate::{gm}::{gr}(...)`)" if gm != module else "")
                ported_bodies.append(f"// {gr}: {how}\n" + it.text(src))
            elif it:
                sig = srcs[next(m for m in MODULES if find_fn(srcs[m], gr))][it.start:it.body_open].strip()
                missing.append(f"- `{gr}`: not ported yet, a stub exists: `{sig}`; call it normally")
            elif g not in SKIP and self.cfns[g][0] != "carg_parser.c":
                missing.append(f"- `{gr}` (static in {self.cfns[g][0]}): not ported yet and has no stub. If you call it, "
                               f"add to your reply a private method `fn {gr}(...)` in src/{gm}.rs with the signature you "
                               "need and the body `todo!()`; it will be translated later with that signature.")
        cur = find_fn(srcs[module], rname)
        cur_txt = cur.text(srcs[module]) if cur else None
        head = self.prompt_context(module, srcs)
        head += f"\n## The whole C file {self.cfns[cfn][0]}, for reference\n```c\n{(C_SRC / self.cfns[cfn][0]).read_text(encoding='latin-1')}```\n"
        if ported_bodies:
            body = "\n\n".join(ported_bodies)
            head += f"\n## Rust functions already ported that `{cfn}` calls\n```rust\n{body[:20000]}\n```\n"
        if missing:
            head += f"\n## Functions `{cfn}` calls that are not ported yet\n" + "\n".join(missing) + "\n"
        head += f"\n## The C function to translate: `{cfn}` ({self.cfns[cfn][0]})\n```c\n{c_listing(cfn, self.cfns, None)}\n```\n"
        if cur_txt:
            head += (f"\n## Its current Rust version in src/{module}.rs (keep this signature)\n```rust\n{cur_txt}\n```\n")
        if cfn == "exec_command":
            want = self.ported_arms() | new_arms
            labels = sorted({l for g in want for l in g if l != "default"})
            head += ("\nTranslate `exec_command` with ONLY the `case` arms for these commands: "
                     + ", ".join(f"'{l}'" for l in labels)
                     + ". Every other command goes to the default arm (\"Unknown command\") for now; later steps "
                       "will add the other arms. Keep everything before and after the switch."
                     + (" Keep the arms that are already in the current Rust version." if cur_txt else ""))
        elif rname in FREE_FNS:
            head += f"\nTranslate `{cfn}` as the free function `{rname}` in src/{module}.rs, with the contract signature."
        else:
            head += f"\nTranslate `{cfn}` as the method `{rname}` on Ed in src/{module}.rs."
        return module, head

    def state_prompt(self, module: str, srcs: dict) -> str:
        cfile = CFILE[module]
        st = STATE_FIELDS[module]
        vs = static_vars(cfile)
        return (self.prompt_context(module, srcs)
                + f"\n## The whole C file {cfile}, for reference\n```c\n{(C_SRC / cfile).read_text(encoding='latin-1')}```\n"
                + f"\n## The `static` variables of {cfile}\n```c\n" + "\n".join(vs) + "\n```\n"
                + (f"\nExceptions: `ustack` is already `self.ustack` (in Ed), and `buffer_head` is node 0 of "
                   "`self.nodes`; keep the NodeId of the yank buffer head in a field.\n" if module == "buffer" else "")
                + f"\nWrite `pub struct {st}` with one field for each of these variables (function-local statics too), "
                  f"and its Default. If any variable has a non-zero C initial value, write `impl Default for {st}` "
                  "by hand with the C values; otherwise `#[derive(Default)]` is fine. String constants "
                  "(`static const char * const`) become Rust `const` items. Reply with only the struct, its Default "
                  "and any consts in the ```rust block.")

    def port(self, unit, new_arms) -> bool:
        kind, name = unit
        tag_base = f"slices/{self.slice_id}/{len(self.state['steps']) + 1:03d}-{kind}-{name}"
        srcs = self.r.srcs()
        if kind == "module":
            from llm.translate import module_prompt
            base_user = module_prompt("carg_parser.c", "carg_parser")
            module = "carg_parser"
        elif kind == "state":
            base_user = self.state_prompt(name, srcs)
            module = name
        else:
            module, base_user = self.fn_prompt(name, srcs, new_arms)
        user = base_user
        # after a reply that hit the output limit, the next attempt uses medium reasoning (kept across restarts)
        hit_limit = f"{kind}:{name}" in self.state.setdefault("hit_limit", [])
        for attempt in range(1, self.a.tries + 1):
            tag = f"{tag_base}/attempt-{attempt}"
            if kind == "module":
                text = self.r.ask(tag, user, attempt, system=MODULE_SYSTEM)
                code = extract_rust(text)
                if not code:
                    user = base_user + "\n\nYour reply had no ```rust block. Reply with the complete module in one ```rust block."
                    continue
                new = dict(srcs)
                new["carg_parser"] = code
                self.save(f"{tag}/carg_parser.rs", code)
                log = ["replaced the whole module carg_parser.rs"]
            else:
                text = self.r.ask(tag, user, attempt, system=SYSTEM + ("\n\n" + CHECKLIST if self.a.checklist else ""),
                                  think="medium" if hit_limit else None)
                hit_limit = getattr(self.r, "last_done_reason", None) == "length"
                if hit_limit and f"{kind}:{name}" not in self.state["hit_limit"]:
                    self.state["hit_limit"].append(f"{kind}:{name}")
                res = self.r.apply(tag, module, text, srcs)
                if res is None:
                    user = base_user + "\n\nYour reply had no ```rust block. Answer in the format given."
                    continue
                new, log = res
            self.r.write(new)
            ok, errs = self.check()
            self.save(f"{tag}/check.txt", "\n".join(e["rendered"] for e in errs)[:60000] or "ok")
            step = {"stage": "port", "slice": self.slice_id, "unit": f"{kind}:{name}", "attempt": attempt,
                    "errors": len(errs), "splice": log}
            self.r.checkpoint(step)
            print(f"  {kind} {name} attempt {attempt}: {'ok' if ok else f'{len(errs)} errors'}", flush=True)
            if ok:
                if kind == "module":
                    self.state["ported"].append("module:carg_parser")
                elif kind == "state":
                    self.state["ported"].append(f"state:{name}")
                else:
                    self.state["ported"].append(name)
                    if name == "exec_command":
                        dflt = {g for g, _, _ in self.arms if "default" in g}
                        self.state["arms"] = sorted(sorted(x) for x in (self.ported_arms() | new_arms | dflt))
                self.r.checkpoint({"stage": "ported", "slice": self.slice_id, "unit": f"{kind}:{name}",
                                   "attempts": attempt})
                return True
            self.r.write(srcs)
            codes = sorted({e["code"] for e in errs if e["code"]})
            explain = "\n\n".join(f"### rustc --explain {c}\n```\n{rustc_explain(c)}\n```" for c in codes)
            rendered = "\n".join(e["rendered"] for e in errs)[:14000]
            prev = extract_rust(text) or text
            user = (base_user + f"\n\n## Your previous answer\n```rust\n{prev[:20000]}\n```\n"
                    + f"\n## cargo check: {len(errs)} errors\n```\n{rendered}\n```\n"
                    + (f"\n## The Rust compiler's explanation of each error code\n{explain}\n" if explain else "")
                    + "\nFix every error. Answer in the same format, with the complete corrected code.")
        self.state["failed"].append(f"{kind}:{name}")
        self.r.checkpoint({"stage": "failed", "slice": self.slice_id, "unit": f"{kind}:{name}"})
        print(f"  !! {kind} {name} did not compile in {self.a.tries} attempts; stub kept", flush=True)
        return False

    def save(self, rel, text):
        self.r.save(rel, text)

    # -- slices
    def smoke(self, sid) -> tuple[int, int, list[str]]:
        """Run the slice's functional checks: (passed, total, notes)."""
        from harness.core import run as hrun
        from llm.repair import C_ED, show
        ok, notes = 0, []
        for args, stdin, mode, what in SMOKE.get(sid, []):
            c = Case("smoke", args, stdin, mode)
            e, r = hrun(C_ED, c, timeout=5), hrun(self.r.binary, c, timeout=5)
            bad = []
            if "stdout" in what and e.stdout != r.stdout:
                bad.append("stdout differs")
            if "files" in what and e.files != r.files:
                bad.append("files differ: " + ", ".join(sorted(k for k in set(e.files) | set(r.files)
                                                                if e.files.get(k) != r.files.get(k))))
            if "exit" in what and (e.exit_code == 0) != (r.exit_code == 0):
                bad.append(f"exit status {r.exit_code}, C {e.exit_code}")
            if r.timed_out:
                bad.append("timed out")
            if b"panicked at" in r.stderr:
                bad.append("panicked: " + show(r.stderr.split(b"\n", 1)[0][-120:]))
            ok += not bad
            notes.append(f"ed {' '.join(args)} <<< {show(stdin)!r}: " + ("works" if not bad else "; ".join(bad)))
        return ok, len(SMOKE.get(sid, [])), notes

    def evaluate_slice(self, sid, scripts, needs) -> dict:
        scope = set(self.in_scope(needs))
        self.r.scope = scope
        self.r.extra = {f"slice-{sid}-{i}": Case(f"slice-{sid}-{i}", args, stdin, mode)
                        for i, (args, stdin, mode) in enumerate(scripts)}
        return self.r.evaluate()

    def run(self):
        needs = self.case_needs()
        for sid, title, scripts in SLICES:
            if self.a.only and sid not in self.a.only.split(","):
                continue
            if self.state["slices"].get(sid, {}).get("done"):
                print(f"== slice {sid} done in an earlier session", flush=True)
                continue
            self.slice_id = sid
            units, new_arms, fns = self.plan(scripts)
            print(f"== slice {sid}: {title}: {len(units)} units, new exec_command arms "
                  f"{label_text(set().union(*new_arms)) if new_arms else 'none'}", flush=True)
            self.save(f"slices/{sid}/plan.json", json.dumps({"units": units, "new_arms": [sorted(x) for x in new_arms],
                                                              "c_functions_run": sorted(fns)}, indent=1))
            t0, calls0 = time.time(), self.state["calls"]
            done_units = [u for u in units if self.unit_done(u)]
            for u in units:
                if self.unit_done(u) or f"{u[0]}:{u[1]}" in self.state["failed"]:
                    continue
                self.port(u, new_arms)
            ok, errs, _ = self.r.build()
            res = self.evaluate_slice(sid, scripts, needs) if ok else {"passed": 0, "total": 0, "cases": []}
            entry = {"title": title, "units": len(units), "failed_units": [f for f in self.state["failed"]],
                     "builds": ok, "in_scope": res["total"], "passed_before_repair": res["passed"]}
            print(f"== slice {sid}: builds={ok}, {res['passed']}/{res['total']} in-scope cases pass", flush=True)
            if ok and res["total"] and res["passed"] < self.a.gate * res["total"]:
                ported_c = {f for f in self.state["ported"] if f in self.cfns}
                ported_c |= {f for f, (c, _, _) in self.cfns.items() if c == "carg_parser.c"}
                self.r.allowed = ported_c
                self.r.step_budget = self.a.repair_steps
                self.r.target = self.a.gate

                def stop_early(history, sid=sid):
                    # the feature works but the tests are not improving: move on
                    k = self.a.stall
                    if len(history) >= k and all(h != "kept" for h in history[-k:]):
                        sp, st, _ = self.smoke(sid)
                        if st and sp == st:
                            return f"functional check passes ({sp}/{st}) and {k} repair steps in a row kept nothing"
                    return None
                self.r.stop_early = stop_early
                self.r.stage_behaviour()
                res = self.evaluate_slice(sid, scripts, needs)
            sp, st, notes = self.smoke(sid) if ok else (0, len(SMOKE.get(sid, [])), [])
            self.save(f"slices/{sid}/functional.md", f"# Slice {sid}: functional check {sp}/{st}\n\n"
                      + "\n".join(f"- {n}" for n in notes) + "\n")
            print(f"   functional check: {sp}/{st} sessions work", flush=True)
            entry.update({"functional": f"{sp}/{st}"})
            entry.update({"passed": res["passed"], "total": res["total"], "calls": self.state["calls"] - calls0,
                          "minutes": round((time.time() - t0) / 60, 1), "done": True,
                          "failing": [c["name"] for c in res["cases"] if not c["passed"]]})
            self.state["slices"][sid] = entry
            self.r.checkpoint({"stage": "slice", "slice": sid, **{k: v for k, v in entry.items() if k != "failing"}})
            snap = self.dir / "slices" / sid / "src"
            shutil.copytree(self.crate / "src", snap, dirs_exist_ok=True)
            print(f"== slice {sid} finished: {res['passed']}/{res['total']} in-scope cases pass", flush=True)
            if ok:
                full = self.r.golden()
                self.save(f"slices/{sid}/features.md", feature_report(full))
                self.save("features.md", feature_report(full))
                print(f"   all golden cases: {full['passed']}/{full['total']}", flush=True)

    def unit_done(self, u) -> bool:
        kind, name = u
        key = {"module": "module:carg_parser", "state": f"state:{name}"}.get(kind, name)
        if name == "exec_command":
            return False  # re-ported whenever new arms are needed (plan() only adds it then)
        return key in self.state["ported"]


CFILE_INV = {c: m for c, m in ORDER}
from llm.repair import CHECKLIST  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="llm.incremental")
    ap.add_argument("--run", default="run2")
    ap.add_argument("--model", default="gpt-oss:20b")
    ap.add_argument("--host", default="http://127.0.0.1:11434")
    ap.add_argument("--num-ctx", type=int, default=98304)
    ap.add_argument("--num-predict", type=int, default=65536, help="output limit per call, reasoning included")
    ap.add_argument("--think", default="high")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--tries", type=int, default=8, help="attempts per unit (and per case in repair)")
    ap.add_argument("--gate", type=float, default=0.8, help="share of in-scope cases a slice should pass")
    ap.add_argument("--repair-steps", type=int, default=12, help="repair steps per slice when below the gate")
    ap.add_argument("--repair-tries", type=int, default=2,
                    help="repair attempts per failing case before moving to the next symptom group")
    ap.add_argument("--stall", type=int, default=3,
                    help="stop repairing a slice whose functional check passes after this many steps that kept nothing")
    ap.add_argument("--suspects", type=int, default=5)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--max-calls", type=int, default=1000)
    ap.add_argument("--max-hours", type=float, default=24)
    ap.add_argument("--checklist", action="store_true")
    ap.add_argument("--only", help="comma-separated slice ids")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    a.target, a.fuzz, a.fuzz_n, a.start_src = a.gate, False, 0, None
    inc = Incremental(a)
    inc.dir.mkdir(parents=True, exist_ok=True)
    if not (a.resume and inc.crate.exists()):
        setup_crate(inc.crate)
    inc.save("args.json", json.dumps(vars(a), indent=1))
    try:
        inc.run()
    except SystemExit as e:
        print(e, flush=True)
    inc.save("state.json", json.dumps(inc.state, indent=1))
    print(json.dumps({"calls": inc.state["calls"], "hours": round(inc.state["seconds"] / 3600, 2),
                      "slices": {k: {x: v.get(x) for x in ("functional", "passed", "total", "failed_units")}
                                 for k, v in inc.state["slices"].items()}}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
