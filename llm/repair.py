"""Phase 3: repair by the LLM, one function at a time, with as much context as fits.

    python -m llm.repair --run p3            # from the raw LLM output (no hand edits)
    python -m llm.repair --run p3 --resume   # continue
    python -m llm.repair --run p3b --checklist

Starting point: the LLM's own modules with none of the hand edits H1-H21:
the phase 1 modules that built (carg_parser, global, regex), signal as kept by
phase 1b, and the best phase 1 attempt of each module that did not build
(buffer, io, main_loop, cli). See START below.

Stage A (compile): errors are mapped to the function that contains them. The
model gets that function, the C function it came from, every error in it with
`rustc --explain` for each error code, the contract and the module's other
signatures, and returns the corrected function. Kept if the errors in that
function go down and no other function gets new errors.

Stage B (behaviour): failing golden cases are grouped by symptom. For the
smallest case of the largest group, the script is minimized against the C ed
(delta debugging), and the tools localize the fault:
  * the C functions the minimized case runs, from the gcov build, with line
    execution counts, so the model sees which C path the case takes;
  * a ranking of those functions by Ochiai suspiciousness over all golden
    cases (run by failing cases, not by passing ones);
  * the Rust panic backtrace, or for a hang a gdb backtrace of the stuck process;
  * functions still marked as placeholders.
The model gets the case (script, expected and actual output), the top suspects
(C with counts and the current Rust), the relevant chapters of the ed manual,
the contract and signatures, and is asked for an analysis first and then the
corrected functions. Kept if the minimized case now matches the C ed and the
number of golden cases passing does not go down.

Stage C (fuzz): once the golden cases pass, differing fuzz scripts (minimized)
become the cases for stage B.

Every prompt, reply, splice and build log is saved under llm/runs/<run>/.
No hand edits are applied in this phase.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from harness.core import Case, compare, run as hrun, STDIN_NAME
import urllib.request

from llm.translate import (C_SRC, CONTRACT, ORDER, ROOT, RUNS, STATE_FIELDS, mechanical_fix, placeholders,
                           setup_crate, signatures)


def chat(messages, model, host, num_ctx, seed, temperature, think=None, num_predict=32768, timeout=7200):
    """Ollama /api/chat. `think` is passed through for reasoning models
    (gpt-oss takes "low", "medium" or "high"); the reasoning comes back in
    message.thinking and is saved next to the reply."""
    body = {"model": model, "messages": messages, "stream": False,
            "options": {"num_ctx": num_ctx, "seed": seed, "temperature": temperature, "num_predict": num_predict}}
    if think:
        body["think"] = think
    req = urllib.request.Request(f"{host}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    d["_seconds"] = round(time.time() - t, 1)
    return d

R1 = RUNS / "run1"
# The LLM's own last version of each module, before any hand edit.
START = {
    "carg_parser": R1 / "p1" / "final-src" / "carg_parser.rs",
    "global": R1 / "p1" / "final-src" / "global.rs",
    "regex": R1 / "p1" / "final-src" / "regex.rs",
    "signal": R1 / "p1b" / "final-src" / "signal.rs",          # phase 1b result (kept)
    "buffer": R1 / "p1" / "buffer" / "attempt-14" / "buffer.rs",  # basis of H1
    "io": R1 / "p1" / "io" / "attempt-6" / "io.rs",              # basis of H2
    "main_loop": R1 / "p1" / "main_loop" / "attempt-1" / "main_loop.fixed.rs",  # basis of H3
    "cli": R1 / "p1" / "cli" / "attempt-6" / "cli.rs",           # basis of H4
}
MODULES = [m for _, m in ORDER]
CFILE = {m: c for c, m in ORDER}
COV_ED = ROOT / "build" / "c-cov" / "ed"
C_ED = ROOT / "build" / "c-plain" / "ed"

SYSTEM = """You are repairing a Rust translation of GNU ed 1.22. The Rust program must behave exactly like the C program: the same bytes on stdout and stderr, the same exit status and the same files written.

The crate's shared types are in ed.rs (given below; you cannot change it). Rules of the crate:
1. All state lives in `Ed`. Each C file's `static` variables are fields of its module's state struct (e.g. `self.buffer.<field>`). Never use `static mut`.
2. C functions are methods on Ed (`self.name(...)`), with exactly the signatures listed. The state structs have no methods.
3. `line_node *` is `NodeId`, an index into `self.nodes`. Node 0 is the buffer head sentinel. The undo stack is `self.ustack`.
4. Text is bytes (Vec<u8>, &[u8]). `const char ** ibufpp` is `&mut Cursor` (`peek()` is 0 at the end, `bump()`, `pos`).
5. The only external crate is libc 0.2. Keep `unsafe` blocks small.
6. Private helpers on Ed must start with the module name and an underscore (e.g. `buffer_dup_line_node`).

Answer in this format:
## Analysis
Reason step by step. Compare the Rust code with the C code line by line for the given case or errors, and state exactly what is wrong and why.
## Fix
One ```rust block containing only the complete items you change: whole functions (inside `impl Ed { ... }` if they are methods), or a whole state struct and its `impl Default`. Do not include unchanged functions. Do not leave placeholders."""

CHECKLIST = """Common mistakes when translating C to Rust, check each one:
- C strings end with a NUL byte; Rust byte strings do not need one, and a copied NUL ends up in the output.
- `#[derive(Default)]` sets every field to 0 or empty. A C static with a non-zero initial value needs `impl Default` by hand.
- `do { ... } while (cond);` runs the body first; as `loop`, it needs `if !cond { break; }` at the end.
- `!x` on an int in C is `x == 0`, not a bitwise not.
- `strtol` accepts leading spaces and a sign.
- C reads `s[0]` of an empty string as NUL; Rust indexing panics.
- C stdio: stdout is fully buffered unless it is a terminal, and stdin may be set unbuffered; output order with child processes depends on it.
- A signal handler may only set a flag; it must not call Rust code that allocates or locks."""


# ---------------------------------------------------------------------------
# Rust source items (functions, structs, impl blocks) with their byte spans

def _mask(src: str) -> str:
    """Same length as src, with the contents of comments, strings and char
    literals replaced by spaces (newlines kept), so braces can be counted."""
    out, i, n = list(src), 0, len(src)

    def blank(a, b):
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "
    while i < n:
        c = src[i]
        if src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif src.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if src.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif src.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            blank(i, j)
            i = j
        elif re.match(r'b?r(#*)"', src[i:i + 8]) and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == "_")):
            m = re.match(r'b?r(#*)"', src[i:])
            end = src.find('"' + m.group(1), i + m.end())
            end = n if end < 0 else end + 1 + len(m.group(1))
            blank(i + m.end(), end - 1 - len(m.group(1)))
            i = end
        elif c == '"' or (c == "b" and src.startswith('b"', i) and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == "_"))):
            j = i + (2 if c == "b" else 1)
            while j < n and src[j] != '"':
                j += 2 if src[j] == "\\" else 1
            blank(i + (2 if c == "b" else 1), j)
            i = j + 1
        elif c == "'" or (c == "b" and src.startswith("b'", i)):
            j = i + (2 if c == "b" else 1)
            m = re.match(r"(\\(x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]+\}|.)|[^\\'\n])'", src[j:j + 12])
            if m:
                blank(j, j + m.end() - 1)
                i = j + m.end()
            else:
                i += 1  # a lifetime such as 'a
        else:
            i += 1
    return "".join(out)


@dataclass
class Item:
    kind: str          # fn, struct, enum, impl
    name: str          # fn/struct/enum name, or the impl header
    start: int
    end: int           # exclusive
    in_impl: str | None = None   # header of the enclosing impl block, for methods
    body_open: int = 0

    def text(self, src: str) -> str:
        return src[self.start:self.end]


FN_RE = re.compile(r"\bfn\s+(\w+)")


def items(src: str) -> list[Item]:
    m = _mask(src)
    out, stack, boundary = [], [], 0
    for i, c in enumerate(m):
        if c == "{":
            stack.append((i, boundary, m[boundary:i]))
            boundary = i + 1
        elif c == "}":
            if not stack:
                continue
            open_i, hstart, header = stack.pop()
            depth = len(stack)
            parent = stack[-1][2].strip() if stack else None
            h = header.strip()
            start = hstart + (len(header) - len(header.lstrip()))
            # include the doc comments directly above (masked to spaces in m)
            ls = src.rfind("\n", 0, start) + 1
            while ls > 0:
                ps = src.rfind("\n", 0, ls - 1) + 1
                if re.match(r"\s*///", src[ps:ls - 1]):
                    ls = ps
                else:
                    break
            if ls < start and re.match(r"\s*///", src[ls:start]):
                start = ls
            fm = FN_RE.search(h)
            if fm and (depth == 0 or (depth == 1 and parent and re.match(r"(unsafe\s+)?impl\b", parent))):
                out.append(Item("fn", fm.group(1), start, i + 1, parent if depth == 1 else None, open_i))
            elif depth == 0:
                sm = re.search(r"\b(struct|enum)\s+(\w+)", h)
                if sm:
                    out.append(Item(sm.group(1), sm.group(2), start, i + 1, None, open_i))
                elif re.match(r"(?:#\[[^\]]*\]\s*)*(unsafe\s+)?impl\b", h):
                    out.append(Item("impl", re.sub(r"\s+", " ", re.sub(r"#\[[^\]]*\]\s*", "", h)), start, i + 1, None, open_i))
            boundary = i + 1
        elif c == ";":
            if not stack:
                h = m[boundary:i]
                cm = re.match(r"\s*((?:#\[[^\]]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?(?:const|static)\s+(\w+))", h)
                if cm:
                    start = boundary + (len(h) - len(h.lstrip()))
                    out.append(Item("const", cm.group(2), start, i + 1))
            boundary = i + 1
    return out


def find_fn(src: str, name: str) -> Item | None:
    return next((it for it in items(src) if it.kind == "fn" and it.name == name), None)


def item_at_line(src: str, line: int) -> Item | None:
    """Innermost function (else struct/impl) containing 1-based line."""
    lines = src.split("\n")
    off = sum(len(l) + 1 for l in lines[:line - 1])
    end = off + (len(lines[line - 1]) if line - 1 < len(lines) else 0)
    cands = [it for it in items(src) if it.start <= end and it.end > off]
    fns = [it for it in cands if it.kind == "fn"]
    pool = fns or [it for it in cands if it.kind != "impl"] or cands
    return min(pool, key=lambda it: it.end - it.start) if pool else None


def _put(dst: str, old: Item | None, reply: str, it: Item) -> str:
    """Replace old (or nothing) in dst with reply's item, re-indented to old's indentation."""
    import textwrap
    rs = reply.rfind("\n", 0, it.start) + 1
    body = textwrap.dedent(reply[rs:it.end]).strip("\n")
    ls = dst.rfind("\n", 0, old.start) + 1
    indent = dst[ls:old.start] if dst[ls:old.start].strip() == "" else ""
    start = ls if indent or ls == old.start else old.start
    return dst[:start] + textwrap.indent(body, indent) + dst[old.end:]


def splice(srcs: dict[str, str], module: str, reply: str) -> tuple[dict[str, str], list[str]]:
    """Put the items of a reply into the modules. Functions replace the function
    of the same name in whichever editable module has it (the target module
    first); new methods go into the target module's `impl Ed`. Structs and
    `impl Default for` blocks replace their namesakes. Returns new sources
    and a log."""
    srcs, log = dict(srcs), []
    # functions at top level or in `impl Ed`; other impl blocks (impl Default for X,
    # impl Drop for X, impl SomeType) are placed whole, with their functions
    rep_items = [it for it in items(reply)
                 if (it.kind == "fn" and (it.in_impl is None or re.match(r"(unsafe\s+)?impl\s+Ed\b", it.in_impl)))
                 or it.kind in ("struct", "enum", "const")
                 or (it.kind == "impl" and not re.match(r"impl Ed$", it.name))]
    uses = re.findall(r"^\s*use\s+[^;]+;", reply, re.M)
    for it in rep_items:
        text = it.text(reply)
        if it.kind == "fn":
            order = [module] + [m for m in MODULES if m != module]
            where = next((m for m in order if find_fn(srcs[m], it.name)), None)
            old_it = find_fn(srcs[where], it.name) if where else None
            stub = re.compile(r"\{\s*(todo!|unimplemented!)\([^)]*\)\s*;?\s*\}")
            if old_it and stub.fullmatch(reply[it.body_open:it.end].strip()) and \
                    not stub.fullmatch(srcs[where][old_it.body_open:old_it.end].strip()):
                # a placeholder in the reply never replaces a function that is already written
                log.append(f"kept existing fn {it.name} in {where}.rs (reply had only a todo!() placeholder)")
                continue
            if old_it and it.in_impl is None and old_it.in_impl is not None:
                # the reply moves a method to top level (e.g. an extern "C" signal handler):
                # remove the method and put the function at the end of the module
                import textwrap
                cur = srcs[where]
                ls = cur.rfind("\n", 0, old_it.start) + 1
                cur = cur[:ls] + cur[old_it.end:].lstrip(" ").removeprefix("\n")
                rs = reply.rfind("\n", 0, it.start) + 1
                srcs[where] = cur.rstrip() + "\n\n" + textwrap.dedent(reply[rs:it.end]).strip("\n") + "\n"
                log.append(f"moved fn {it.name} from impl to top level in {where}.rs")
            elif where:
                srcs[where] = _put(srcs[where], find_fn(srcs[where], it.name), reply, it)
                log.append(f"replaced fn {it.name} in {where}.rs")
            else:
                s = srcs[module]
                is_method = it.in_impl is not None or re.search(r"\(\s*&(mut\s+)?self", text)
                imp = next((x for x in items(s) if x.kind == "impl" and re.match(r"impl Ed\b", x.name)), None)
                if is_method and imp:
                    pos = imp.end - 1
                    import textwrap
                    rs = reply.rfind("\n", 0, it.start) + 1
                    body = textwrap.indent(textwrap.dedent(reply[rs:it.end]).strip("\n"), "    ")
                    srcs[module] = s[:pos].rstrip() + "\n\n" + body + "\n" + s[pos:]
                    log.append(f"added method {it.name} to {module}.rs")
                else:
                    srcs[module] = s.rstrip() + "\n\n" + text.strip() + "\n"
                    log.append(f"added fn {it.name} to {module}.rs")
        elif it.kind == "impl" and " for " not in it.name and any(
                x.kind == "impl" and x.name == it.name for m in MODULES for x in items(srcs[m])):
            # an inherent impl that exists (e.g. `impl ArgParser`): merge its functions by name
            where = next(m for m in [module] + MODULES if any(x.kind == "impl" and x.name == it.name
                                                               for x in items(srcs[m])))
            for f in [x for x in items(reply) if x.kind == "fn" and x.in_impl and
                      re.sub(r"\s+", " ", x.in_impl) == it.name and it.start <= x.start < it.end]:
                cur = srcs[where]
                old_f = next((x for x in items(cur) if x.kind == "fn" and x.name == f.name and x.in_impl and
                              re.sub(r"\s+", " ", x.in_impl) == it.name), None)
                if old_f:
                    srcs[where] = _put(cur, old_f, reply, f)
                    log.append(f"replaced fn {it.name}::{f.name} in {where}.rs")
                else:
                    imp = next(x for x in items(cur) if x.kind == "impl" and x.name == it.name)
                    import textwrap
                    rs = reply.rfind("\n", 0, f.start) + 1
                    body = textwrap.indent(textwrap.dedent(reply[rs:f.end]).strip("\n"), "    ")
                    srcs[where] = cur[:imp.end - 1].rstrip() + "\n\n" + body + "\n" + cur[imp.end - 1:]
                    log.append(f"added fn {it.name}::{f.name} to {where}.rs")
        else:
            key = (it.kind, it.name)
            where = next((m for m in [module] + MODULES
                          if any((x.kind, x.name) == key for x in items(srcs[m]))), None)
            if where:
                old = next(x for x in items(srcs[where]) if (x.kind, x.name) == key)
                srcs[where] = _put(srcs[where], old, reply, it)
                log.append(f"replaced {it.kind} {it.name} in {where}.rs")
            else:
                srcs[module] = srcs[module].rstrip() + "\n\n" + text.strip() + "\n"
                log.append(f"added {it.kind} {it.name} to {module}.rs")
    def imported(src):
        names = set()
        for path, body in re.findall(r"^\s*use\s+([\w:]+?)(?:::\{([^}]*)\})?\s*;", src, re.M):
            if body:
                names |= {n.strip().split(" as ")[-1].strip() for n in body.split(",") if n.strip() and n.strip() != "self"}
                if "self" in [n.strip() for n in body.split(",")]:
                    names.add(path.split("::")[-1])
            else:
                names.add(path.split("::")[-1])
        return names
    deduped = []
    for u in uses:
        have = imported(srcs[module])
        m = re.match(r"\s*use\s+([\w:]+?)::\{([^}]*)\}\s*;", u)
        if m:
            keep = [n.strip() for n in m.group(2).split(",") if n.strip() and
                    (n.strip().split(" as ")[-1].strip() not in have if n.strip() != "self"
                     else m.group(1).split("::")[-1] not in have)]
            if not keep:
                continue
            u = f"use {m.group(1)}::{{{', '.join(keep)}}};"
        else:
            m2 = re.match(r"\s*use\s+([\w:]+)\s*;", u)
            if m2 and m2.group(1).split("::")[-1] in have:
                continue
        deduped.append(u)
    for u in deduped:
        if u.strip() not in srcs[module]:
            # after the header (//! comments, #![...] attributes) and existing `use` lines
            lines = srcs[module].split("\n")
            at = 0
            for i, l in enumerate(lines):
                if re.match(r"\s*(//!|#!\[|use\s|$)", l):
                    at = i + 1
                else:
                    break
            lines.insert(at, u.strip())
            srcs[module] = "\n".join(lines)
            log.append(f"added `{u.strip()}` to {module}.rs")
    return srcs, log


# ---------------------------------------------------------------------------
# C side: functions, per-case line coverage

def c_functions() -> dict[str, tuple[str, int, int]]:
    """C function name -> (file, first line, last line), from gcov."""
    out = {}
    d = ROOT / "build" / "c-cov"
    for c, _ in ORDER:
        stem = c[:-2]
        p = subprocess.run(["gcov", "--json-format", "--stdout", f"{stem}.gcno"], cwd=d, capture_output=True, text=True)
        for line in p.stdout.splitlines():
            try:
                j = json.loads(line)
            except json.JSONDecodeError:
                continue
            for f in j["files"]:
                if f["file"].endswith(c):
                    for fn in f["functions"]:
                        out[fn["name"]] = (c, fn["start_line"], fn["end_line"])
    return out


def c_coverage(case: Case) -> dict[str, dict[int, int]]:
    """Run case on the gcov build: C file -> {line: count} for this case only."""
    d = ROOT / "build" / "c-cov"
    for g in d.glob("*.gcda"):
        g.unlink()
    hrun(COV_ED, case)
    out = {}
    for c, _ in ORDER:
        stem = c[:-2]
        if not (d / f"{stem}.gcda").exists():
            continue
        p = subprocess.run(["gcov", "--json-format", "--stdout", f"{stem}.gcda"], cwd=d, capture_output=True, text=True)
        for line in p.stdout.splitlines():
            try:
                j = json.loads(line)
            except json.JSONDecodeError:
                continue
            for f in j["files"]:
                if f["file"].endswith(c):
                    out[c] = {l["line_number"]: l["count"] for l in f["lines"]}
    return out


def executed_fns(cov: dict[str, dict[int, int]], cfns: dict) -> set[str]:
    return {name for name, (c, a, b) in cfns.items() if any(cov.get(c, {}).get(l, 0) > 0 for l in range(a, b + 1))}


def c_listing(name: str, cfns: dict, cov: dict | None) -> str:
    c, a, b = cfns[name]
    src = (C_SRC / c).read_text().splitlines()
    # include the comment block right above the function
    while a > 1 and (src[a - 2].strip().startswith(("/*", "*")) or src[a - 2].strip() == ""):
        a -= 1
        if src[a - 1].strip().startswith("/*"):
            break
    lines = []
    for n in range(a, b + 1):
        if cov is None:
            lines.append(src[n - 1])
            continue
        cnt = cov.get(c, {}).get(n)
        tag = "      -" if cnt is None else ("  #####" if cnt == 0 else f"{cnt:7d}")
        lines.append(f"{tag}: {src[n - 1]}")
    return "\n".join(lines)


def manual(chapters=("Line addressing", "Regular expressions", "Commands", "The 's' Command", "Diagnostics")) -> str:
    """Chapters of the ed manual (doc/ed.texi), markup mostly removed."""
    t = (C_SRC / "doc" / "ed.texi").read_text(encoding="latin-1")
    parts = re.split(r"\n@node ", t)
    keep = [p for p in parts if p.split("\n", 1)[0].strip() in chapters]
    s = "\n".join(keep)
    s = re.sub(r"@(?:code|samp|var|emph|strong|kbd|w|file|option|env|command|uref|email)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"^@(?:chapter|section)\s+", "### ", s, flags=re.M)
    s = re.sub(r"^@(?:item|itemx)\s+", "* ", s, flags=re.M)
    s = re.sub(r"^@(?:cindex|table|end|example|noindent|ifnothtml|ifhtml|sp|node|need|display|multitable|tab).*\n", "", s, flags=re.M)
    return s.replace("@@", "@").replace("@{", "{").replace("@}", "}")


def rustc_explain(code: str, max_lines: int = 70) -> str:
    p = subprocess.run(["rustc", "--explain", code], capture_output=True, text=True)
    lines = p.stdout.strip().splitlines()
    return "\n".join(lines[:max_lines]) + ("\n(...)" if len(lines) > max_lines else "")


# ---------------------------------------------------------------------------

def load_case(name: str) -> tuple[Case, dict]:
    d = json.loads((ROOT / "golden" / f"{name}.json").read_text())
    return Case.from_json(d["case"]), d


def differs(case: Case, binary: Path, timeout: float = 3.0) -> list[str]:
    return compare(hrun(C_ED, case, timeout=timeout), hrun(binary, case, timeout=timeout))


def diff_kind(case: Case, binary: Path) -> str | None:
    """What kind of difference a case shows: the panic location if the Rust
    program panics, else which outputs differ. None if there is no difference."""
    exp, act = hrun(C_ED, case, timeout=3), hrun(binary, case, timeout=3)
    d = compare(exp, act)
    if not d:
        return None
    m = re.search(rb"panicked at (src/\w+\.rs:\d+)", act.stderr)
    if m:
        return "panic " + m.group(1).decode()
    if act.timed_out:
        return "timeout"
    return " ".join(sorted({x.split(" ", 1)[0] for x in d}))


def minimize(case: Case, binary: Path) -> Case:
    """Line-based delta debugging of stdin against the C ed. A smaller script is
    kept only if it shows the same kind of difference (same panic location, or
    the same outputs differing), so the minimized case keeps the original bug."""
    try:
        lines = case.stdin.decode().splitlines(keepends=True)
    except UnicodeDecodeError:
        return case

    def mk(ls):
        return Case(case.name, case.args, "".join(ls).encode(), case.mode, case.files, case.source)
    kind = diff_kind(case, binary)
    if kind is None:
        return case

    def differs(c, binary):  # noqa: F811  (same kind of difference only)
        return diff_kind(c, binary) == kind
    n = 2
    while len(lines) >= 2:
        chunk = max(1, len(lines) // n)
        reduced = False
        for i in range(0, len(lines), chunk):
            trial = lines[:i] + lines[i + chunk:]
            if trial and differs(mk(trial), binary):
                lines, n, reduced = trial, max(n - 1, 2), True
                break
        if not reduced:
            if chunk == 1:
                break
            n = min(len(lines), n * 2)
    return mk(lines)


def rust_backtrace(case: Case, binary: Path) -> tuple[str, list[str]]:
    """Crate frames of a panic, and the Rust function names in them."""
    r = hrun(binary, case, timeout=5, env_extra={"RUST_BACKTRACE": "1"})
    err = r.stderr.decode("utf-8", "replace")
    if "panicked at" not in err:
        return "", []
    lines, keep, names = err.splitlines(), [], []
    for i, l in enumerate(lines):
        if "panicked at" in l:
            keep += [l] + lines[i + 1:i + 2]
        m = re.match(r"\s*\d+: (ed::\S+)", l)
        if m and not re.search(r"\b(core|alloc|std)::", m.group(1)):
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            loc = re.search(r"(src/\w+\.rs:\d+)", nxt)
            keep.append(m.group(1) + (f"  ({loc.group(1)})" if loc else ""))
            fn = re.search(r"(\w+)(?:::h[0-9a-f]+)?$", m.group(1))
            if fn:
                names.append(fn.group(1))
    return "\n".join(keep[:40]), names


def hang_backtrace(case: Case, binary: Path, wait: float = 3.0) -> tuple[str, list[str]]:
    """For a case that does not finish: attach gdb to the stuck process and
    return its backtrace and the Rust function names in it."""
    tmp = Path(tempfile.mkdtemp(prefix="edhang-"))
    try:
        for n, data in case.files.items():
            (tmp / n).write_bytes(data)
        sp = tmp / STDIN_NAME
        sp.write_bytes(case.stdin)
        env = {"LC_ALL": "C", "PATH": "/usr/bin:/bin", "HOME": str(tmp), "TERM": "dumb"}
        with open(sp, "rb") as fin:
            stdin = fin if case.mode == "file" else subprocess.PIPE
            p = subprocess.Popen(["ed", *case.args], executable=str(binary), cwd=tmp, env=env, stdin=stdin,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if case.mode == "pipe":
                try:
                    p.stdin.write(case.stdin)
                    p.stdin.flush()
                except BrokenPipeError:
                    pass
            time.sleep(wait)
            if p.poll() is not None:
                return "", []
            g = subprocess.run(["gdb", "-p", str(p.pid), "-batch", "-ex", "bt 25"], capture_output=True, text=True, timeout=60)
            p.kill()
            p.wait()
        frames = [l for l in g.stdout.splitlines() if re.match(r"#\d+", l)]
        names = []
        for f in frames:
            m = re.search(r"ed::\w+::\{impl#\d+\}::(\w+)|ed::\w+::(\w+)", f)
            if m:
                names.append(m.group(1) or m.group(2))
        short = [re.sub(r" \(.*?\) at ", " at ", f)[:200] for f in frames]
        return "\n".join(short), names
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def rust_blocks(text: str) -> list[str]:
    """The fenced code blocks of a reply, read fence by fence. Blocks tagged
    rust (or rs) are preferred; untagged blocks are used only if there are none."""
    blocks, lang, buf = [], None, None
    for line in text.split("\n"):
        m = re.match(r"\s*```\s*([\w+-]*)\s*$", line)
        if m and buf is None:
            lang, buf = m.group(1).lower(), []
        elif m and buf is not None and not m.group(1):
            blocks.append((lang, "\n".join(buf)))
            lang, buf = None, None
        elif buf is not None:
            buf.append(line)
    tagged = [b for l, b in blocks if l in ("rust", "rs")]
    return tagged or [b for l, b in blocks if l == ""]


def show(b: bytes) -> str:
    """Bytes as text: printable ASCII, tab and newline as they are, others as \\xNN."""
    return "".join(chr(c) if 32 <= c < 127 or c in (9, 10) else f"\\x{c:02x}" for c in b)


def case_block(case: Case, binary: Path) -> str:
    exp, act = hrun(C_ED, case, timeout=3), hrun(binary, case, timeout=3)
    files = ", ".join(f"{k} ({len(v)} bytes)" for k, v in sorted(case.files.items()))
    txt = case.files.get("test.txt", b"")
    out = [f"command line: ed {' '.join(case.args)}",
           f"stdin is a {'regular file' if case.mode == 'file' else 'pipe'} (an error makes ed exit when stdin is a file)",
           f"files in the directory: {files}"]
    if txt and b"test.txt" in case.stdin + " ".join(case.args).encode():
        out.append("test.txt:\n```\n" + show(txt)[:1200] + "\n```")
    out.append("script (stdin):\n```\n" + show(case.stdin)[:2500] + "\n```")
    out.append("expected (C ed): exit " + str(exp.exit_code) + "\nstdout:\n```\n" + show(exp.stdout)[:2000]
               + "\n```\nstderr:\n```\n" + show(exp.stderr)[:800] + "\n```")
    out.append("actual (Rust): exit " + str(act.exit_code) + (" (timed out: killed after 3 s)" if act.timed_out else "")
               + "\nstdout:\n```\n" + show(act.stdout)[:2000]
               + "\n```\nstderr:\n```\n" + show(act.stderr)[:1500] + "\n```")
    d = compare(exp, act)
    out.append("differences:\n```\n" + "\n".join(d)[:3000] + "\n```")
    return "\n\n".join(out)


def symptom(c: dict) -> str:
    d = "\n".join(c["diffs"])
    m = re.search(r"panicked at (src/\w+\.rs:\d+)", d)
    if m:
        return "panic " + m.group(1)
    if "timed out" in d or "timeout" in d:
        return "timeout"
    return c["diffs"][0].split("\n")[0][:60] if c["diffs"] else "?"


LETTER = {**dict.fromkeys("aic", "append / insert / change (a, i, c)"),
          **dict.fromkeys("djmtxy", "delete / join / move / copy (d, j, m, t, x, y)"),
          **dict.fromkeys("pnlz=", "print (p, n, l, z, =)"),
          **dict.fromkeys("eEfrwWqQ", "files and quitting (e, f, r, w, q)"),
          "u": "undo (u)", "k": "marks (k)", "!": "shell commands (!)", "s": "substitute (s)",
          **dict.fromkeys("gvGV", "global (g, v, G, V)")}
WORDS = [("append|insert|change", "a"), ("delete|join|move|copy|paste|yank|transfer", "d"),
         ("print|list|equals|number|scroll", "p"), ("edit|file|read|write|quit", "e"), ("undo", "u"),
         ("mark", "k"), ("bang|shell|filter", "!")]


def feature(name: str) -> str:
    """Which ed feature a golden case tests, from its name."""
    if name.startswith(("up-cli-", "opt-")):
        return "command-line options"
    if name.startswith(("up-err-", "err-")):
        return "error handling"
    if name.startswith("addr-"):
        return "addressing"
    if name.startswith("subst-"):
        return LETTER["s"]
    if name.startswith("glob-"):
        return LETTER["g"]
    rest = name[len("up-ed-"):] if name.startswith("up-ed-") else name[len("cmd-"):] if name.startswith("cmd-") else name
    for pat, letter in WORDS:
        if re.match(pat, rest):
            return LETTER[letter]
    return LETTER.get(rest[:1], "other")


def feature_report(res: dict) -> str:
    rows: dict[str, list[int]] = {}
    for c in res["cases"]:
        feat = feature(c["name"])
        r = rows.setdefault(feat, [0, 0])
        r[0] += c["passed"]
        r[1] += 1
    out = [f"# Golden cases passing by feature: {res['passed']}/{res['total']}", "",
           "| Feature | Passing | Cases |", "|---|---|---|"]
    out += [f"| {f} | {p} | {n} |" for f, (p, n) in sorted(rows.items(), key=lambda kv: -kv[1][0] / kv[1][1])]
    return "\n".join(out) + "\n"


class Repair:
    def __init__(self, a):
        self.a = a
        self.dir = RUNS / a.run
        self.crate = self.dir / "crate"
        self.state_path = self.dir / "state.json"
        self.state = json.loads(self.state_path.read_text()) if a.resume and self.state_path.exists() else \
            {"calls": 0, "seconds": 0.0, "steps": [], "tried": {}}
        self.t0 = time.time()
        self.cfns = None
        # Optional limits, used by llm.incremental for one feature slice:
        self.scope = None        # golden case names that count (None: all)
        self.extra = {}          # extra cases (name -> Case), compared with the C ed directly
        self.allowed = None      # C functions the model may be pointed at (None: all)
        self.step_budget = None  # stage B steps in this call
        self.target = None       # share of cases to reach (None: --target)
        self.stop_early = None   # callable(history of step results) -> reason or None

    # -- files and building
    def save(self, rel, text):
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def srcs(self) -> dict[str, str]:
        return {m: (self.crate / "src" / f"{m}.rs").read_text() for m in MODULES}

    def write(self, srcs):
        for m, s in srcs.items():
            (self.crate / "src" / f"{m}.rs").write_text(s)

    def setup(self):
        if self.a.resume and self.crate.exists():
            return
        setup_crate(self.crate)
        start = {m: Path(self.a.start_src) / f"{m}.rs" for m in MODULES} if self.a.start_src else START
        for m, p in start.items():
            shutil.copy(p, self.crate / "src" / f"{m}.rs")
        self.save("start.json", json.dumps({m: str(p.resolve().relative_to(ROOT)) for m, p in start.items()}, indent=1))
        shutil.copytree(self.crate / "src", self.dir / "start-src", dirs_exist_ok=True)

    def build(self, release=True) -> tuple[bool, list[dict], str]:
        cmd = ["cargo", "build", "--message-format=json"] + (["--release"] if release else [])
        p = subprocess.run(cmd, cwd=self.crate, capture_output=True, text=True, timeout=900)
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
        return p.returncode == 0, errs, p.stderr[-4000:]

    def golden(self) -> dict:
        rep = self.dir / "check.json"
        subprocess.run([sys.executable, "-m", "harness", "check", "--ed", str(self.binary), "-q", "-j", str(self.a.jobs),
                        "--json", str(rep)], cwd=ROOT, capture_output=True, text=True)
        return json.loads(rep.read_text())

    def evaluate(self) -> dict:
        """Golden check restricted to self.scope, plus self.extra compared with the C ed."""
        res = self.golden()
        if self.scope is not None:
            res["cases"] = [c for c in res["cases"] if c["name"] in self.scope]
        for name, case in self.extra.items():
            d = differs(case, self.binary)
            res["cases"].append({"name": name, "source": "slice", "passed": not d, "diffs": d})
        res["passed"] = sum(c["passed"] for c in res["cases"])
        res["total"] = len(res["cases"])
        return res

    def case_of(self, name: str) -> Case:
        return self.extra[name] if name in self.extra else load_case(name)[0]

    @property
    def binary(self) -> Path:
        return self.crate / "target" / "release" / "ed"

    # -- model
    def ask(self, tag: str, user: str, attempt: int, system: str | None = None, think: str | None = None) -> str:
        if self.a.dry_run:
            self.save(f"{tag}/prompt.md", user)
            raise SystemExit(f"dry run: prompt for {tag} written, {len(user)} chars")
        if self.over_budget():
            raise SystemExit("budget reached")
        seed = self.a.seed + attempt - 1
        temp = min(0.3 + 0.15 * (attempt - 1), 0.8)
        if system is None:
            system = SYSTEM + ("\n\n" + CHECKLIST if self.a.checklist else "")
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        self.save(f"{tag}/prompt.md", f"<!-- seed {seed} temperature {temp} num_ctx {self.a.num_ctx} -->\n\n"
                  + "\n\n".join(f"### {m['role']}\n{m['content']}" for m in msgs))
        try:
            d = chat(msgs, self.a.model, self.a.host, self.a.num_ctx, seed, temp, think or self.a.think,
                     num_predict=getattr(self.a, "num_predict", 32768))
        except (TimeoutError, OSError) as e:
            self.save(f"{tag}/response.md", f"<!-- request failed: {e!r} -->")
            return ""
        self.state["calls"] += 1
        self.state["seconds"] += d["_seconds"]
        text = d["message"]["content"]
        meta = {k: d.get(k) for k in ("model", "_seconds", "prompt_eval_count", "eval_count", "done_reason")}
        self.save(f"{tag}/response.md", text)
        if d["message"].get("thinking"):
            self.save(f"{tag}/thinking.md", d["message"]["thinking"])
        self.save(f"{tag}/meta.json", json.dumps(meta, indent=1))
        self.last_done_reason = meta.get("done_reason")
        # The model server's VRAM use grows over a long run until it spills into system
        # memory, and generation drops from ~95 to ~14 tokens/s. After a slow long reply,
        # unload the model; the next call reloads it (a few seconds).
        if (meta.get("eval_count") or 0) > 2000 and meta["_seconds"] and meta["eval_count"] / meta["_seconds"] < 40:
            try:
                req = urllib.request.Request(f"{self.a.host}/api/generate", data=json.dumps(
                    {"model": self.a.model, "keep_alive": 0}).encode(), headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=120).read()
                print(f"  (slow reply, {meta['eval_count'] / meta['_seconds']:.0f} tokens/s: model unloaded)", flush=True)
            except OSError:
                pass
        print(f"  [{tag}] {meta['_seconds']}s prompt={meta['prompt_eval_count']} out={meta['eval_count']} "
              f"{meta['done_reason']}", flush=True)
        if (meta["prompt_eval_count"] or 0) >= self.a.num_ctx - 64:
            print("  !! prompt filled the context window", flush=True)
        return text

    def over_budget(self) -> bool:
        return self.state["calls"] >= self.a.max_calls or (time.time() - self.t0) / 3600 >= self.a.max_hours

    def checkpoint(self, step: dict):
        self.state["steps"].append(step)
        self.save("state.json", json.dumps(self.state, indent=1))
        snap = self.dir / "src"
        shutil.copytree(self.crate / "src", snap, dirs_exist_ok=True)

    def apply(self, tag: str, module: str, text: str, srcs: dict) -> tuple[dict, list[str]] | None:
        code = "\n".join(rust_blocks(text))
        if not code.strip():
            return None
        new, log = splice(srcs, module, code)
        fixes = []
        for m in MODULES:
            if new[m] != srcs[m]:
                fixed, f = mechanical_fix(new[m], m, self.crate / "src")
                if f:
                    new[m], fixes = fixed, fixes + [{"module": m, **x} for x in f]
        self.save(f"{tag}/splice.json", json.dumps({"log": log, "mechanical_fixes": fixes}, indent=1))
        for m in MODULES:
            if new[m] != srcs[m]:
                self.save(f"{tag}/{m}.rs", new[m])
        return new, log

    # -- shared context
    def contract_block(self, module: str, srcs: dict) -> str:
        others = "\n\n".join(f"// module {m}\n{signatures(m)}" for m in MODULES)
        st = STATE_FIELDS.get(module)
        own = [it for it in items(srcs[module]) if it.kind in ("struct", "enum") or
               (it.kind == "impl" and "Default for" in it.name)]
        helpers = [srcs[module][it.start:it.body_open].strip().split("\n")[-1].strip()
                   for it in items(srcs[module]) if it.kind == "fn"]
        states = set(STATE_FIELDS.values())
        types = []
        for m in MODULES:
            if m == module:
                continue
            for it in items(srcs[m]):
                if it.kind in ("struct", "enum") and it.name not in states and re.search(r"\bpub\b", it.text(srcs[m])[:200]):
                    types.append(f"// src/{m}.rs\n" + it.text(srcs[m]))
        uses_now = "\n".join(re.findall(r"^\s*use\s+[^;]+;", srcs[module], re.M))
        return (f"## ed.rs (shared types; fixed)\n```rust\n{(CONTRACT / 'ed.rs').read_text()}```\n\n"
                f"## `use` lines at the top of src/{module}.rs now (do not repeat them)\n```rust\n{uses_now}\n```\n\n"
                f"## Contract signatures of every module\n```rust\n{others}\n```\n\n"
                + (f"## Public types of the other modules, with their fields (as they are now)\n```rust\n"
                   + "\n\n".join(types) + "\n```\n\n" if types else "") +
                f"## Types and state in src/{module}.rs now\n```rust\n" + "\n\n".join(it.text(srcs[module]) for it in own) + "\n```\n\n"
                f"## All functions in src/{module}.rs now (signatures)\n```rust\n" + "\n".join(helpers) + "\n```\n")

    def c_file_block(self, names: list[str], cfile: str | None = None) -> str:
        """The whole C file of the first function, for its statics, macros and helpers."""
        cn = next((self.c_for(n) for n in names if n and self.c_for(n)), None)
        cfile = cfile or (self.cfns[cn][0] if cn else None)
        if not cfile:
            return ""
        return f"\n## The whole C file {cfile}, for reference\n```c\n{(C_SRC / cfile).read_text(encoding='latin-1')}```\n"

    def c_for(self, rust_name: str) -> str | None:
        if rust_name in self.cfns:
            return rust_name
        for m in MODULES:
            if rust_name.startswith(m + "_") and rust_name[len(m) + 1:] in self.cfns:
                return rust_name[len(m) + 1:]
        return None

    # -- stage A
    def stage_compile(self):
        tried = self.state["tried"]
        while True:
            ok, errs, tail = self.build()
            if ok:
                print("== stage A: the crate builds", flush=True)
                return True
            srcs = self.srcs()
            by_item: dict[tuple, list] = {}
            for e in errs:
                if not e["file"] or not e["file"].startswith("src/"):
                    continue
                m = Path(e["file"]).stem
                if m not in srcs:
                    continue
                it = item_at_line(srcs[m], e["line"])
                key = (m, it.kind if it else "module", it.name if it else "(module)")
                by_item.setdefault(key, []).append(e)
            print(f"== stage A: {len(errs)} errors in {len(by_item)} items", flush=True)
            todo = sorted(by_item.items(), key=lambda kv: -len(kv[1]))
            todo = [kv for kv in todo if tried.get("A:" + "/".join(kv[0]), 0) < self.a.tries]
            if not todo:
                print("!! stage A stalled: every item with errors has used its attempts", flush=True)
                return False
            (module, kind, name), ierrs = todo[0]
            key = "A:" + f"{module}/{kind}/{name}"
            tried[key] = tried.get(key, 0) + 1
            attempt = tried[key]
            tag = f"A/{len(self.state['steps']) + 1:03d}-{module}-{name}/attempt-{attempt}"
            it = next((x for x in items(srcs[module]) if x.kind == kind and x.name == name), None)
            cur = it.text(srcs[module]) if it else srcs[module]
            cname = self.c_for(name) if kind == "fn" else None
            codes = sorted({e["code"] for e in ierrs if e["code"]})
            explain = "\n\n".join(f"### rustc --explain {c}\n```\n{rustc_explain(c)}\n```" for c in codes)
            rendered = "\n".join(e["rendered"] for e in ierrs)[:14000]
            impl_note = f"(it is inside `{it.in_impl}`)" if it and it.in_impl else ""
            user = (self.contract_block(module, srcs)
                    + (f"\n## The C function {cname} ({CFILE[module]})\n```c\n{c_listing(cname, self.cfns, None)}\n```\n" if cname else "")
                    + self.c_file_block([cname] if cname else [], CFILE[module])
                    + f"\n## The Rust {kind} `{name}` in src/{module}.rs {impl_note}\n```rust\n{cur}\n```\n"
                    + f"\n## cargo build: {len(ierrs)} errors in this {kind} ({len(errs)} in the crate)\n```\n{rendered}\n```\n"
                    + (f"\n## The Rust compiler's explanation of each error code\n{explain}\n" if explain else "")
                    + f"\nFix every error in `{name}`. Keep its behaviour the same as the C code.")
            text = self.ask(tag, user, attempt)
            res = self.apply(tag, module, text, srcs)
            step = {"stage": "A", "tag": tag, "item": f"{module}/{name}", "errors_before": len(ierrs), "total_before": len(errs)}
            if res is None:
                step["result"] = "no code"
                self.checkpoint(step)
                continue
            new, log = res
            self.write(new)
            ok2, errs2, _ = self.build()
            mine = [e for e in errs2 if e["file"] == f"src/{module}.rs" and (it2 := item_at_line(new[module], e["line"]))
                    and it2.name == name]
            others_before = len(errs) - len(ierrs)
            others_after = len(errs2) - len(mine)
            borrowck = {"E0499", "E0502", "E0505", "E0506", "E0382", "E0596", "E0597", "E0503", "E0716", "E0507"}
            phase_advanced = any(e["code"] not in borrowck for e in errs) and all(e["code"] in borrowck for e in errs2)
            keep = ok2 or (len(mine) < len(ierrs) and (others_after <= others_before or phase_advanced))
            step.update({"errors_after": len(mine), "total_after": len(errs2), "splice": log,
                         "result": "kept" if keep else "reverted"})
            self.save(f"{tag}/build-errors.txt", "\n".join(e["rendered"] for e in errs2)[:60000])
            if keep:
                tried[key] = 0 if len(mine) else tried[key]
            else:
                self.write(srcs)
            print(f"  {module}/{name}: {len(ierrs)} -> {len(mine)} errors here, crate {len(errs)} -> {len(errs2)}: "
                  f"{step['result']}", flush=True)
            self.checkpoint(step)

    # -- stage B
    def suspects(self, case: Case, bt_names: list[str], res: dict, cov_cache: dict, srcs: dict) -> list[str]:
        cov = c_coverage(case)
        ran = executed_fns(cov, self.cfns)
        if self.allowed is not None:
            ran &= self.allowed
        failing = {c["name"] for c in res["cases"] if not c["passed"]}
        names = {c["name"] for c in res["cases"]}
        cov_cache = {n: v for n, v in cov_cache.items() if n in names}
        nf = max(1, len(failing))
        score = {}
        for f in ran:
            ef = sum(1 for n in failing if f in cov_cache.get(n, ()))
            ep = sum(1 for n, s in cov_cache.items() if n not in failing and f in s)
            score[f] = ef / math.sqrt(nf * (ef + ep)) if ef + ep else 0.0
        ph = {f for m in MODULES for f, _, _ in placeholders(srcs[m])}
        ranked = []
        for n in bt_names:  # frames from the panic or the hang, innermost first
            if n not in ranked and any(find_fn(srcs[m], n) for m in MODULES):
                ranked.append(n)
        # then by suspiciousness; a function still marked as a placeholder gets +0.1;
        # ties go to the function run by fewer golden cases (more specific)
        spec = {f: sum(1 for s in cov_cache.values() if f in s) for f in ran}
        rest = sorted((f for f in ran if f not in ranked), key=lambda f: (-(score[f] + 0.1 * (f in ph)), spec[f]))
        ranked += rest
        return ranked, cov, score

    def coverage_cache(self) -> dict[str, list[str]]:
        p = self.dir / "c-coverage.json"
        if p.exists():
            return json.loads(p.read_text())
        print("== recording C function coverage of every golden case", flush=True)
        out = {}
        for g in sorted((ROOT / "golden").glob("*.json")):
            case, _ = load_case(g.stem)
            out[g.stem] = sorted(executed_fns(c_coverage(case), self.cfns))
        p.write_text(json.dumps(out))
        return out

    def stage_behaviour(self, source="golden"):
        cov_cache = self.coverage_cache()
        tried = self.state["tried"]
        target = self.target if self.target is not None else self.a.target
        steps, history = 0, []
        while True:
            if self.step_budget is not None and steps >= self.step_budget:
                print(f"== stage B: step budget ({self.step_budget}) used", flush=True)
                return
            why = self.stop_early(history) if self.stop_early and history else None
            if why:
                print(f"== stage B: stopping early: {why}", flush=True)
                return
            steps += 1
            ok, errs, _ = self.build()
            if not ok:
                print("!! the crate does not build; back to stage A", flush=True)
                if not self.stage_compile():
                    return
                continue
            res = self.evaluate()
            print(f"== stage B: {res['passed']}/{res['total']} cases pass "
                  f"({self.state['calls']} calls, {self.state['seconds'] / 3600:.1f} h of generation)", flush=True)
            if self.scope is None:
                self.save("features.md", feature_report(res))
            if res["passed"] >= target * res["total"]:
                print(f"== stage B: target reached ({res['passed']}/{res['total']} >= {target:.0%})", flush=True)
                return
            fails = [c for c in res["cases"] if not c["passed"]]
            cases = []
            if fails:
                groups: dict[str, list] = {}
                for c in fails:
                    groups.setdefault(symptom(c), []).append(c)
                for sym, cs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
                    cs = sorted(cs, key=lambda c: len(self.case_of(c["name"]).stdin))
                    for c in cs[:3]:
                        if tried.get("B:" + c["name"], 0) < getattr(self.a, "repair_tries", self.a.tries):
                            cases.append((c["name"], self.case_of(c["name"]), sym))
                            break
            elif self.a.fuzz:
                cases = self.fuzz_cases()
            if not cases:
                print("== stage B: nothing left to try", flush=True)
                return
            name, case, sym = cases[0]
            key = "B:" + name
            tried[key] = tried.get(key, 0) + 1
            attempt = tried[key]
            mcase = minimize(case, self.binary)
            srcs = self.srcs()
            bt, names = rust_backtrace(mcase, self.binary)
            if not bt and hrun(self.binary, mcase, timeout=3).timed_out:
                bt, names = hang_backtrace(mcase, self.binary)
                bt = ("The Rust program did not finish. gdb backtrace of the stuck process:\n" + bt) if bt else ""
            elif bt:
                bt = "The Rust program panicked. Backtrace (crate frames):\n" + bt
                pm = re.search(r"panicked at (src/(\w+)\.rs):(\d+)", bt)
                if pm and pm.group(2) in srcs:
                    it = item_at_line(srcs[pm.group(2)], int(pm.group(3)))
                    if it and it.kind == "fn" and "todo!()" in it.text(srcs[pm.group(2)]):
                        cn = self.c_for(it.name)
                        ran_c = executed_fns(c_coverage(mcase), self.cfns)
                        if cn and cn not in ran_c:
                            bt += (f"\n\nThe panic is the `todo!()` of `{it.name}` ({pm.group(1)}), which is not ported "
                                   f"yet. The C program does not call {cn} for this case. Either the Rust caller should "
                                   f"not call it here, or (if the Rust code needs it, e.g. where C sets the variable "
                                   f"directly) translate `{it.name}` now from its C code, shown below.")
                            rest = [n for n in names if n != it.name]
                            names = rest[:1] + [it.name] + rest[1:]   # the caller first, then the stub
                            if self.allowed is not None:
                                self.allowed = self.allowed | {cn}
                        else:
                            bt += (f"\n\nThe panic is the `todo!()` of `{it.name}` ({pm.group(1)}): it is still a stub "
                                   "(an earlier translation of it did not compile). The C program calls it for this "
                                   f"case, so translate `{it.name}` now from the C code shown.")
                            names = [it.name] + [n for n in names if n != it.name]
                            if self.allowed is not None and cn:
                                self.allowed = self.allowed | {cn}
            ranked, cov, score = self.suspects(mcase, names, res, cov_cache, srcs)
            tool_top = ranked[:8]
            triage = (f"## A test case where the Rust program differs from the C ed\n{case_block(mcase, self.binary)}\n"
                      + (f"\n{bt}\n" if bt else "")
                      + "\n## C functions this case runs, with the number of lines run in each\n"
                      + "\n".join(f"- {f} ({self.cfns[f][0]}): {sum(1 for l in range(self.cfns[f][1], self.cfns[f][2] + 1) if cov.get(self.cfns[f][0], {}).get(l, 0) > 0)} lines"
                                   + (f", suspiciousness {score[f]:.2f}" if f in score else "")
                                   for f in sorted(executed_fns(cov, self.cfns), key=lambda f: (self.cfns[f][0], self.cfns[f][1])))
                      + "\n\nSuspiciousness is the Ochiai score over all golden cases: high when a function runs in failing "
                        "cases and not in passing ones. Functions still marked as placeholders in the Rust code: "
                      + (", ".join(sorted({f for m in MODULES for f, _, _ in placeholders(srcs[m])})) or "none") + "\n"
                      + "\nWhich functions most likely contain the fault that causes this difference? Think about which "
                        "function produces the wrong output or error. Reply with a short reason and then one line "
                        "`FUNCTIONS: name1, name2, name3, name4` (at most four, most likely first).")
            tag0 = f"B/{len(self.state['steps']) + 1:03d}-{name}/attempt-{attempt}"
            tri = self.ask(tag0 + "/triage", triage, attempt, think="medium" if self.a.think else None)
            m = re.search(r"FUNCTIONS:\s*(.+)", tri)
            picked = [f.strip(" `*") for f in m.group(1).split(",")] if m else []
            picked = [f for f in picked if self.c_for(f) or any(find_fn(srcs[x], f) for x in MODULES)]
            top = []
            for f in names[:2] + picked[:4] + tool_top[:2]:
                if f not in top and (self.c_for(f) or any(find_fn(srcs[x], f) for x in MODULES)):
                    top.append(f)
            top = top[:self.a.suspects]
            module = next((m for m in MODULES for f in top[:1] if find_fn(srcs[m], f)), "main_loop")
            blocks = []
            for f in top:
                cn = self.c_for(f)
                rm = next((m for m in MODULES if find_fn(srcs[m], f)), None)
                part = f"### `{f}`" + (f" (suspiciousness {score.get(cn, 0):.2f})" if cn in score else "")
                if cn:
                    part += (f"\nC, {self.cfns[cn][0]}, with how many times each line ran for this case "
                             f"(##### = not run, - = no code):\n```c\n{c_listing(cn, self.cfns, cov)}\n```")
                if rm:
                    part += f"\nRust, src/{rm}.rs:\n```rust\n{find_fn(srcs[rm], f).text(srcs[rm])}\n```"
                blocks.append(part)
            ran = sorted(executed_fns(cov, self.cfns), key=lambda f: (self.cfns[f][0], self.cfns[f][1]))
            tag = f"B/{len(self.state['steps']) + 1:03d}-{name}/attempt-{attempt}"
            self.save(f"{tag}/case.json", json.dumps(mcase.to_json(), indent=1))
            user = (self.contract_block(module, srcs)
                    + f"\n## Relevant chapters of the ed manual\n{manual()}\n"
                    + f"\n## A test case where the Rust program differs from the C ed\n{case_block(mcase, self.binary)}\n"
                    + (f"\n{bt}\n" if bt else "")
                    + f"\n## C functions this case runs\n{', '.join(ran)}\n"
                    + f"\n## The most likely faulty functions, C and Rust side by side\n" + "\n\n".join(blocks) + "\n"
                    + self.c_file_block(top)
                    + "\nFind the cause of the difference and fix it. The fault may be in a function not shown; "
                      "if so, say which one and give its corrected version.")
            text = self.ask(tag, user, attempt)
            res_apply = self.apply(tag, module, text, srcs)
            step = {"stage": "B", "tag": tag, "case": name, "symptom": sym, "suspects": top, "model_picked": picked,
                    "tool_ranked": tool_top,
                    "script_lines": mcase.stdin.count(b"\n"), "passed_before": res["passed"]}
            if res_apply is None:
                step["result"] = "no code"
                history.append("no code")
                self.checkpoint(step)
                continue
            new, log = res_apply
            self.write(new)
            ok2, errs2, _ = self.build()
            step["splice"] = log
            if not ok2:
                # one round of compile feedback on the change itself
                rendered = "\n".join(e["rendered"] for e in errs2)[:12000]
                text2 = self.ask(tag + "-build", user + "\n\n## Your previous answer\n" + text +
                                 f"\n\n## It does not build:\n```\n{rendered}\n```\nFix the errors in your change. Same format.", attempt,
                                 think="medium" if self.a.think else None)
                ra2 = self.apply(tag + "-build", module, text2, srcs)
                if ra2:
                    new, log = ra2
                    self.write(new)
                    ok2, errs2, _ = self.build()
                    step["splice_build_fix"] = log
            if not ok2:
                self.write(srcs)
                self.build()
                step["result"] = "build failed, reverted"
            else:
                fixed = not differs(mcase, self.binary)
                after = self.evaluate()
                newly = sorted({c["name"] for c in res["cases"] if c["passed"]} -
                               {c["name"] for c in after["cases"] if c["passed"]})
                step.update({"case_fixed": fixed, "passed_after": after["passed"], "regressions": newly})
                if fixed and after["passed"] >= res["passed"]:
                    step["result"] = "kept"
                    tried[key] = 0
                else:
                    self.write(srcs)
                    self.build()
                    step["result"] = "reverted"
            history.append(step["result"])
            print(f"  {name} [{sym}] suspects {top[:3]}: {step['result']} "
                  f"({step.get('passed_before')} -> {step.get('passed_after')})", flush=True)
            self.checkpoint(step)

    def fuzz_cases(self) -> list:
        from harness.fuzz import gen_case
        out = []
        for i in range(self.a.fuzz_n):
            seed = 7 * 1_000_000 + i
            if self.state["tried"].get(f"B:fuzz-{seed}", 0) >= self.a.tries:
                continue
            c = gen_case(seed)
            if differs(c, self.binary):
                out.append((f"fuzz-{seed}", c, "fuzz"))
                break
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="llm.repair")
    ap.add_argument("--run", default="p3")
    ap.add_argument("--model", default="gpt-oss:20b")
    ap.add_argument("--think", default="high", help='reasoning level for reasoning models ("low", "medium", "high"); "" for none')
    ap.add_argument("--host", default="http://127.0.0.1:11436")
    ap.add_argument("--num-ctx", type=int, default=49152)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--tries", type=int, default=4, help="attempts per item or case")
    ap.add_argument("--suspects", type=int, default=5, help="functions shown side by side")
    ap.add_argument("--fuzz-n", type=int, default=2000)
    ap.add_argument("--target", type=float, default=0.7, help="stop when this share of golden cases passes")
    ap.add_argument("--fuzz", action="store_true", help="after all golden cases pass, repair fuzz differences")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--max-calls", type=int, default=400)
    ap.add_argument("--max-hours", type=float, default=16)
    ap.add_argument("--checklist", action="store_true", help="add the C-to-Rust pitfall list to the prompt")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--start-src", help="start from this src directory instead of the raw LLM modules (for testing)")
    ap.add_argument("--dry-run", action="store_true", help="build the first prompt only, no model call")
    a = ap.parse_args(argv)
    r = Repair(a)
    r.dir.mkdir(parents=True, exist_ok=True)
    r.setup()
    r.cfns = c_functions()
    r.save("args.json", json.dumps(vars(a), indent=1))
    try:
        if r.stage_compile():
            r.stage_behaviour()
    except SystemExit as e:
        print(e, flush=True)
    r.save("state.json", json.dumps(r.state, indent=1))
    print(json.dumps({"calls": r.state["calls"], "hours": round(r.state["seconds"] / 3600, 2),
                      "steps": len(r.state["steps"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
