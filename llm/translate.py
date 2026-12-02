"""LLM translation pipeline (FR3): GNU ed C -> Rust, one C file at a time.

    python -m llm.translate --run run1                 # full pipeline
    python -m llm.translate --run nofb --no-feedback   # baseline: one shot per file

Phase 1 (compile loop): for each C file in ORDER, ask the local model for the
whole Rust module, write it into the crate (other untranslated modules stay as
todo!() stubs from rust/contract/stubs), run `cargo build`, and feed compiler
errors back up to --compile-tries times. If the module still does not build,
the stub is kept and the file is marked for a human (hand edit).

Phase 2 (test loop): with every module in place, run the golden check, give
the model failing cases plus the C file and Rust module it names as the likely
cause, and keep a new version only if more cases pass. Up to --test-rounds.

Every prompt, response, extracted module and build log is saved under
llm/runs/<run>/ unedited.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
C_SRC = ROOT / "third_party" / "ed-1.22"
CONTRACT = ROOT / "rust" / "contract"
RUNS = ROOT / "llm" / "runs"
VENDOR = ROOT / "rust" / "vendor"

# C file -> Rust module, in translation order (leaves first).
ORDER = [
    ("carg_parser.c", "carg_parser"),
    ("signal.c", "signal"),
    ("global.c", "global"),
    ("buffer.c", "buffer"),
    ("io.c", "io"),
    ("regex.c", "regex"),
    ("main_loop.c", "main_loop"),
    ("main.c", "cli"),
]

SYSTEM = """You translate C code from GNU ed 1.22 into Rust. The Rust program must behave exactly like the C program: same bytes on stdout and stderr, same exit status, same files written.

You are translating ONE C file into ONE module of an existing Rust crate. The crate's shared types are in ed.rs (given below). Follow these rules:

1. Implement every function listed in the module's stub, with exactly the signature shown. Keep the doc comments' contract. You may add private helper functions, constants and types.
2. The C file's `static` variables become fields of the module's state struct (e.g. BufferState), which must keep `#[derive(Default)]` (implement Default by hand if a field needs a non-zero default). Access them through `self.<module>.<field>`. Never use `static mut`.
3. C functions become methods in `impl Ed { ... }` taking &mut self or &self. Functions from other C files are methods on Ed too (see the signatures of the other modules below); call them as `self.name(...)`, for example `self.search_line_node(addr)`, `self.set_error_msg("...")`, `self.disable_interrupts()`. Never write `self.buffer.name(...)`, `self.signal.name(...)` etc.: the state structs only hold data fields and have no methods. Your own helper methods are also called as `self.helper(...)`.
4. `line_node *` is `NodeId`, an index into `self.nodes`. Node 0 is the buffer head sentinel. `undo_atom` stack is `self.ustack`.
5. Text is bytes: use Vec<u8> and &[u8], never String, except for error messages (&str / String).
6. `const char ** ibufpp` is `&mut Cursor`: `cur.peek()` is `**ibufpp` (0 at end), `cur.bump()` is `*(*ibufpp)++`, `cur.pos` is the offset.
7. Write output with std::io::Write on std::io::stdout() / std::io::stderr(). Flush stdout before running a shell command, before reading from stdin for an interactive prompt, and before exiting. Use std::process::Command with "/bin/sh" "-c" for system()/popen().
8. resize_buffer() is not needed: use Vec. There is no setjmp/longjmp: see check_signals in signal.rs.
9. The only external crate is libc 0.2 (use it for regcomp/regexec/regfree, signals, isatty, fstat, ioctl, strerror). Keep `unsafe` to the smallest possible blocks. Do not use any other crate.
10. Private helpers: write them as free functions in the module, or as methods on Ed whose names start with the module name and an underscore (e.g. `buffer_dup_line_node`), because other modules also add methods to Ed.
11. Do not leave todo!(), unimplemented!() or placeholder bodies. Translate every function completely.

Reply with the complete Rust source of the module in a single ```rust code block and nothing else."""


def ollama_chat(messages, model, host, num_ctx, seed, temperature=0.2, timeout=7200):
    body = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {"num_ctx": num_ctx, "seed": seed, "temperature": temperature, "num_predict": 16384},
    }
    req = urllib.request.Request(f"{host}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    d["_seconds"] = round(time.time() - t, 1)
    return d


def extract_rust(text: str) -> str | None:
    blocks = re.findall(r"```(?:rust|rs)?\s*\n(.*?)```", text, re.S)
    if not blocks:
        return None
    return max(blocks, key=len)


def signatures(module: str) -> str:
    """The pub API of a stub: signature lines only."""
    src = (CONTRACT / "stubs" / f"{module}.rs").read_text()
    keep = [l for l in src.splitlines() if re.match(r"\s*(pub fn|pub struct|pub enum|impl|}|///)", l)]
    return "\n".join(l.replace("{ todo!() }", ";") for l in keep)


def setup_crate(crate: Path) -> None:
    if crate.exists():
        shutil.rmtree(crate)
    (crate / "src").mkdir(parents=True)
    shutil.copy(CONTRACT / "Cargo.toml", crate / "Cargo.toml")
    shutil.copy(CONTRACT / "main.rs", crate / "src" / "main.rs")
    shutil.copy(CONTRACT / "ed.rs", crate / "src" / "ed.rs")
    for _, m in ORDER:
        shutil.copy(CONTRACT / "stubs" / f"{m}.rs", crate / "src" / f"{m}.rs")
    lock = CONTRACT / "Cargo.lock"
    if lock.exists():
        shutil.copy(lock, crate / "Cargo.lock")
    (crate / ".cargo").mkdir()
    (crate / ".cargo" / "config.toml").write_text(
        '[source.crates-io]\nreplace-with = "vendored"\n'
        f'[source.vendored]\ndirectory = "{VENDOR}"\n'
        '[net]\noffline = true\n'
    )


def ed_method_names(module_src: str) -> set[str]:
    """Methods that exist on Ed: every stub's pub fns plus fns in this module's impl Ed."""
    names = set()
    for p in (CONTRACT / "stubs").glob("*.rs"):
        names |= set(re.findall(r"pub fn (\w+)\(&(?:mut )?self", p.read_text()))
    names |= set(re.findall(r"fn (\w+)\(\s*&(?:mut )?self", module_src))
    return names


def mechanical_fix(code: str, module: str | None = None, src_dir: Path | None = None) -> tuple[str, list[dict]]:
    """Logged, deterministic rewrites of one recurring mistake: calling an Ed
    method or shared field through a module's state struct. Like `cargo fix`,
    it changes nothing else. Returns the code and a log of rewrites."""
    names = ed_method_names(code)
    log = []
    mods = "|".join(STATE_FIELDS)

    def call(m):
        if m.group(2) in names:
            log.append({"from": m.group(0), "to": f"self.{m.group(2)}("})
            return f"self.{m.group(2)}("
        return m.group(0)

    code = re.sub(rf"self\.({mods})\.(\w+)\(", call, code)

    def shared(m):
        log.append({"from": m.group(0), "to": f"self.{m.group(2)}"})
        return f"self.{m.group(2)}"

    code = re.sub(rf"self\.({mods})\.(nodes|ustack)\b", shared, code)

    # an undo atom's head/tail is a NodeId: `X.head.q_forw` -> `self.nodes[X.head].q_forw`
    def node_field(m):
        to = f"self.nodes[{m.group(1)}].{m.group(3)}"
        log.append({"from": m.group(0), "to": to})
        return to

    code = re.sub(r"(self\.ustack\[[^\[\]]+\]\.(head|tail))\.(q_forw|q_back|pos|len)\b", node_field, code)

    # A helper such as `fn resize_buffer(&mut self, buf: &mut Vec<u8>, ...)` whose body
    # never uses self is called with `&mut self.<module>.<field>` arguments, which
    # the borrow checker rejects. Make it an associated fn: same body, no self.
    for name in [m.group(1) for m in re.finditer(r"fn (\w+)\(&mut self, ([^)]*&mut [^)]*)\)", code)]:
        if name in ed_method_names(""):
            continue  # a contract method; leave it
        # positions are looked up in the current text, which earlier rewrites changed
        m = re.search(rf"fn {name}\(&mut self, ([^)]*&mut [^)]*)\)", code)
        if not m:
            continue
        body_start = code.index("{", m.end())
        depth, i = 0, body_start
        while i < len(code):
            depth += {"{": 1, "}": -1}.get(code[i], 0)
            if depth == 0:
                break
            i += 1
        body = code[body_start:i + 1]
        if re.search(r"\bself\b", body):
            continue
        n_calls = len(re.findall(rf"self\.{name}\(", code))
        code = code[:m.start()] + f"fn {name}({m.group(1)})" + code[m.end():]
        code = re.sub(rf"self\.{name}\(", f"Self::{name}(", code)
        log.append({"from": f"fn {name}(&mut self, ...) and {n_calls} self.{name}( calls",
                    "to": f"associated fn {name}(...) and Self::{name}( calls"})

    # Private helpers on Ed must not share a name with another module's helper
    # (rule 10 of the system prompt). Prefix colliding ones with the module name.
    if module and src_dir:
        contract = ed_method_names("")
        # standard trait methods (impl Default, Drop, ...) are not helpers
        trait_fns = {"default", "drop", "fmt", "clone", "eq", "ne", "cmp", "partial_cmp", "hash", "from",
                     "into", "deref", "deref_mut", "next", "as_ref"}
        mine = set(re.findall(r"\n    fn (\w+)\(", code)) - contract - trait_fns
        theirs = set()
        for p in src_dir.glob("*.rs"):
            if p.stem != module:
                theirs |= set(re.findall(r"\n    (?:pub )?fn (\w+)\(", p.read_text()))
        for name in sorted(mine & theirs):
            new = f"{module}_{name}"
            n = len(re.findall(rf"\b(self\.|Self::){name}\(", code))
            code = re.sub(rf"\n    fn {name}\(", f"\n    fn {new}(", code)
            code = re.sub(rf"\b(self\.|Self::){name}\(", rf"\g<1>{new}(", code)
            log.append({"from": f"helper {name} (also defined in another module), {n} calls", "to": new})
    return code, log


def cargo_build(crate: Path, release: bool = False) -> tuple[bool, str]:
    cmd = ["cargo", "build", "--quiet", "--color", "never"]
    if release:
        cmd.append("--release")
    p = subprocess.run(cmd, cwd=crate, capture_output=True, text=True, timeout=600)
    return p.returncode == 0, (p.stdout + p.stderr)


# Contract-specific explanations, added after the matching error kind (by code
# and a phrase from the message). Fixed table, the same for every module.
HINTS = [
    ("E0610", "`usize` is a primitive type",
     "NodeId is a plain usize index, not a struct: write `self.nodes[lp].q_forw`, not `lp.q_forw`."),
    ("E0499", "cannot borrow `*self` as mutable more than once",
     "Do not keep a reference into self (e.g. `&mut self.ustack[i]` or `&mut self.nodes[i]`) while calling "
     "another self method. Keep the index (usize) instead and index again after the call: "
     "`let i = self.push_undo_atom(..)?; ...; self.ustack[i].tail = lp;`. Copy small values out first."),
    ("E0502", "cannot borrow `*self` as",
     "Copy the value you need out of self into a local first (NodeId, i32 and LineNode are Copy), "
     "then call the method."),
    ("E0599", "found for struct `",
     "The state structs have no methods. Call Ed methods as `self.name(...)`."),
]


def hint_for(first_line: str) -> str | None:
    for code, phrase, hint in HINTS:
        if code in first_line and phrase in first_line:
            return hint
    return None


def errors_only(log: str, limit_chars: int = 12000) -> str:
    """rustc errors grouped by kind: a count per kind, then one full diagnostic
    (code snippet, notes, help) per kind, most frequent first. No warnings."""
    blocks = re.split(r"\n(?=(?:error|warning)(?:\[E\d+\])?: )", log)
    errs = [b.strip() for b in blocks if re.match(r"error(\[E\d+\])?: ", b.strip())
            and not b.strip().startswith("error: could not compile")]
    if not errs:
        return log[-limit_chars:]
    groups: dict[str, list[str]] = {}
    for b in errs:
        groups.setdefault(b.splitlines()[0], []).append(b)
    kinds = sorted(groups.items(), key=lambda kv: -len(kv[1]))
    head = [f"{len(errs)} errors of {len(kinds)} kinds:"] + [f"  {len(v):4d} x {k}" for k, v in kinds]
    out, n = ["\n".join(head)], 0
    for k, v in kinds:
        ex = v[0]
        if n + len(ex) > limit_chars:
            out.append("(further examples omitted)")
            break
        locs = [re.search(r"--> (\S+)", b) for b in v[1:12]]
        more = ", ".join(m.group(1) for m in locs if m)
        h = hint_for(k)
        out.append(f"## {len(v)} x {k}\n{ex}" + (f"\nsame error also at: {more}" if more else "")
                   + (f"\nHINT: {h}" if h else ""))
        n += len(ex)
    return "\n\n".join(out)


STATE_FIELDS = {"buffer": "BufferState", "global": "GlobalState", "io": "IoState", "cli": "CliState",
                "main_loop": "MainLoopState", "regex": "RegexState", "signal": "SignalState"}


def static_vars(cfile: str) -> list[str]:
    """`static` variable declarations of a C file: file scope (not functions,
    not constant strings) and function scope (with the function's name)."""
    out, func = [], None
    for line in (C_SRC / cfile).read_text().splitlines():
        m = re.match(r"^[A-Za-z].*?\b(\w+)\s*\(", line)
        if m and not line.rstrip().endswith(";"):
            func = m.group(1)
        if re.match(r"^static\b", line) and not re.search(r"\(", line.split("/*")[0]):
            if "const char * const" in line:
                continue
            out.append(line.strip())
        elif re.match(r"^\s+static\b", line) and not re.search(r"\bstatic\s+\w[\w\s\*]*\w\s*\(", line):
            out.append(f"{line.strip()}    /* inside {func}() */")
    return out


def state_checklist(cfile: str, module: str) -> str:
    st = STATE_FIELDS.get(module)
    vs = static_vars(cfile)
    if not st or not vs:
        return ""
    return (f"## Checklist: the fields of {st}\nThese are the `static` variables of {cfile}. Each one must become a "
            f"field of `pub struct {st}` (do not leave the struct empty), and the code must use it as "
            f"`self.{module}.<field>`:\n```c\n" + "\n".join(vs) + "\n```\n"
            "String constants (`static const char * const`) become Rust `const` items instead.\n"
            + ("Exceptions: `ustack` is already `self.ustack` (in Ed), and `buffer_head` is node 0 of "
               "`self.nodes`; `yank_buffer_head` should also be a node in `self.nodes` whose NodeId you keep "
               "in a field. Line nodes are always `self.nodes[id]`.\n" if module == "buffer" else "")
            + "\n")


PLACEHOLDER = re.compile(r"not (fully )?implemented|placeholder|for now|simplif|dummy value|stub implementation|"
                         r"todo!|unimplemented!", re.I)


def placeholders(code: str) -> list[tuple[str, int, str]]:
    """(function, line number, line) for each line that marks an incomplete
    translation. The contract's '//! STUB' header line is ignored."""
    out, fn = [], "(module level)"
    for i, line in enumerate(code.splitlines(), 1):
        m = re.match(r"\s*(?:pub )?fn (\w+)", line)
        if m:
            fn = m.group(1)
        if line.lstrip().startswith("//! STUB"):
            continue
        if PLACEHOLDER.search(line):
            out.append((fn, i, line.strip()))
    return out


def n_errors(log: str) -> int:
    return len(re.findall(r"^error(\[E\d+\])?: (?!could not compile)", log, re.M))


def module_prompt(cfile: str, module: str) -> str:
    others = "\n\n".join(f"// module {m} (from {c})\n{signatures(m)}" for c, m in ORDER if m != module)
    return (
        f"## ed.rs (shared types, already written)\n```rust\n{(CONTRACT / 'ed.rs').read_text()}```\n\n"
        f"## Signatures of the other modules (call these; do not reimplement them)\n```rust\n{others}\n```\n\n"
        f"## Stub for the module you write: src/{module}.rs\n```rust\n{(CONTRACT / 'stubs' / f'{module}.rs').read_text()}```\n\n"
        f"## ed.h (for reference; already translated in ed.rs and the signatures above)\n```c\n{(C_SRC / 'ed.h').read_text()}```\n\n"
        + (f"## carg_parser.h\n```c\n{(C_SRC / 'carg_parser.h').read_text()}```\n\n" if module in ("carg_parser", "cli") else "")
        + f"## The C file to translate: {cfile}\n```c\n{(C_SRC / cfile).read_text()}```\n\n"
        + state_checklist(cfile, module)
        + f"Write the complete src/{module}.rs."
    )


class Run:
    def __init__(self, a):
        self.a = a
        self.dir = RUNS / a.run
        self.dir.mkdir(parents=True, exist_ok=True)
        self.crate = self.dir / "crate"
        self.log = []
        self.n_calls = 0
        self.n_fixes = 0

    def save(self, rel: str, text: str) -> None:
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def ask(self, tag: str, messages, attempt: int = 1) -> str:
        """Retries use a different seed and a higher temperature, so a retry
        is not a copy of the previous reply."""
        self.n_calls += 1
        seed = self.a.seed + attempt - 1
        temp = min(0.2 + 0.15 * (attempt - 1), 0.8)
        self.save(f"{tag}/prompt.md", f"<!-- seed {seed} temperature {temp} -->\n\n" +
                  "\n\n".join(f"### {m['role']}\n{m['content']}" for m in messages))
        try:
            d = ollama_chat(messages, self.a.model, self.a.host, self.a.num_ctx, seed, temp)
        except (TimeoutError, OSError) as e:
            self.save(f"{tag}/response.md", f"<!-- request failed: {e!r} -->")
            print(f"  [{tag}] request failed: {e!r}", flush=True)
            return f"(request failed: {e!r})"
        text = d["message"]["content"]
        meta = {k: d.get(k) for k in ("model", "_seconds", "prompt_eval_count", "eval_count", "done_reason")}
        self.save(f"{tag}/response.md", text)
        self.save(f"{tag}/meta.json", json.dumps(meta, indent=1))
        print(f"  [{tag}] {meta['_seconds']}s prompt={meta['prompt_eval_count']} out={meta['eval_count']} {meta['done_reason']}", flush=True)
        return text

    def phase1(self) -> dict:
        """With --resume: modules marked built in p1/status.json are kept; every
        other module is reset to its stub and translated again. Nothing on disk
        is moved or deleted; new attempts are numbered after existing ones."""
        resume = self.a.resume and self.crate.exists()
        if not resume:
            setup_crate(self.crate)
        sp = self.dir / "p1" / "status.json"
        status = json.loads(sp.read_text()) if resume and sp.exists() else {}
        if resume:
            for _, m in ORDER:
                if not status.get(m, {}).get("built"):
                    shutil.copy(CONTRACT / "stubs" / f"{m}.rs", self.crate / "src" / f"{m}.rs")
        for cfile, module in ORDER:
            if resume and status.get(module, {}).get("built"):
                print(f"== {cfile}: built in an earlier session, kept", flush=True)
                continue
            if resume and status.get(module, {}).get("human"):
                print(f"== {cfile}: handed to a human in an earlier session, stub kept", flush=True)
                continue
            first = 1 + len(list((self.dir / "p1" / module).glob("attempt-*"))) if resume else 1
            print(f"== {cfile} -> src/{module}.rs", flush=True)
            base = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": module_prompt(cfile, module)}]
            messages = list(base)
            ok, tries, last_err, prev_code = False, 0, "", None
            # error counts of all completed attempts of this module, oldest first
            history = []
            for d in sorted((self.dir / "p1" / module).glob("attempt-*"), key=lambda d: int(d.name.split("-")[1])):
                if (d / "build.log").exists():
                    history.append(n_errors((d / "build.log").read_text()))
            if resume and first > 1:
                # continue from the last completed attempt: its code and its errors
                done = sorted((self.dir / "p1" / module).glob("attempt-*"),
                              key=lambda d: int(d.name.split("-")[1]))
                done = [d for d in done if (d / "build.log").exists() and (d / f"{module}.rs").exists()]
                if done:
                    d = done[-1]
                    fixed = d / f"{module}.fixed.rs"
                    prev_code = (fixed if fixed.exists() else d / f"{module}.rs").read_text()
                    last_err = errors_only((d / "build.log").read_text())
                    if not self.a.no_fixer:
                        refixed, fixes = mechanical_fix(prev_code, module, self.crate / "src")
                        if fixes and refixed != prev_code:
                            # the fixer gained rules since that attempt: apply them, rebuild
                            prev_code = refixed
                            self.save(f"p1/{module}/{d.name}/fixer-on-resume.json", json.dumps(fixes, indent=1))
                            self.n_fixes += len(fixes)
                            (self.crate / "src" / f"{module}.rs").write_text(prev_code)
                            okr, outr = cargo_build(self.crate)
                            self.save(f"p1/{module}/{d.name}/build-on-resume.log", outr)
                            last_err = errors_only(outr)
                            (self.crate / "src" / f"{module}.rs").write_text(
                                (CONTRACT / "stubs" / f"{module}.rs").read_text())
                    messages = base + [
                        {"role": "assistant", "content": f"```rust\n{prev_code}```"},
                        {"role": "user", "content": "cargo build failed with these errors (full rustc output, "
                         "including the lines and rustc's suggested fixes):\n```\n" + last_err +
                         "\n```\nFix every error. Reply with the complete corrected src/" + module +
                         ".rs in one ```rust block."}]
                    print(f"   continuing from {d.name}", flush=True)
            max_tries = 1 if self.a.no_feedback else self.a.compile_tries
            while tries < max_tries:
                tries += 1
                tag = f"p1/{module}/attempt-{first + tries - 1}"
                text = self.ask(tag, messages, tries)
                code = extract_rust(text)
                if code is None:
                    last_err = "no ```rust block in reply"
                    self.save(f"{tag}/build.log", last_err)
                    messages = base + [{"role": "assistant", "content": text},
                                       {"role": "user", "content": "Your reply had no ```rust code block. Reply with the complete module in one ```rust block."}]
                    continue
                self.save(f"{tag}/{module}.rs", code)
                if not self.a.no_fixer:
                    code, fixes = mechanical_fix(code, module, self.crate / "src")
                    if fixes:
                        self.save(f"{tag}/fixer.json", json.dumps(fixes, indent=1))
                        self.save(f"{tag}/{module}.fixed.rs", code)
                        self.n_fixes += len(fixes)
                (self.crate / "src" / f"{module}.rs").write_text(code)
                ok, out = cargo_build(self.crate)
                self.save(f"{tag}/build.log", out)
                if ok:
                    break
                history.append(n_errors(out))
                if len(history) >= 4 and min(history[-3:]) >= min(history[:-3]):
                    print(f"  !! {module}: no improvement on the best error count ({min(history)}) "
                          f"in 3 attempts, stopping", flush=True)
                    last_err = errors_only(out)
                    break
                same = code == prev_code
                prev_code = code
                if same and tries > 1:
                    # two identical replies in a row: the loop has stalled
                    print(f"  !! {module}: identical reply twice in a row, stopping", flush=True)
                    last_err = errors_only(out)
                    break
                last_err = errors_only(out)
                # keep the context small: original request + latest attempt + its errors
                note = ("Your last reply was identical to the one before it, so the errors are unchanged. "
                        "Change the lines the errors point to. " if same else "")
                messages = base + [
                    {"role": "assistant", "content": f"```rust\n{code}```"},
                    {"role": "user", "content": "cargo build failed with these errors (full rustc output, "
                     "including the lines and rustc's suggested fixes):\n```\n" + last_err +
                     "\n```\n" + note + "Fix every error. Reply with the complete corrected src/" + module +
                     ".rs in one ```rust block."},
                ]
            if not ok:
                print(f"  !! {module} does not build after {tries} tries; leaving it for a human", flush=True)
                if not self.a.no_feedback:
                    # restore stub so later modules still get compile feedback
                    shutil.copy(CONTRACT / "stubs" / f"{module}.rs", self.crate / "src" / f"{module}.rs")
            status[module] = {"built": ok, "tries": tries, "last_errors": None if ok else last_err,
                              "first_attempt": first, "human": not ok}
            self.save("p1/status.json", json.dumps(status, indent=1))
        snap = self.dir / "p1" / "final-src"
        if snap.exists():
            shutil.rmtree(snap)
        shutil.copytree(self.crate / "src", snap)
        return status

    def golden(self, binary: Path) -> dict:
        rep = self.dir / "check.json"
        subprocess.run([sys.executable, "-m", "harness", "check", "--ed", str(binary), "-q", "--json", str(rep)],
                       cwd=ROOT, capture_output=True, text=True)
        return json.loads(rep.read_text())

    def complete(self) -> dict:
        """Phase 1b: the compiler cannot see a function that was left as a
        placeholder. Find them by their comments, ask for the full translation
        of those functions, rebuild with compile feedback, and keep the result
        only if it builds, has fewer placeholders, and passes no fewer golden cases."""
        res = {}
        ok, out = cargo_build(self.crate, release=True)
        binary = self.crate / "target" / "release" / "ed"
        base = self.golden(binary)["passed"] if ok else -1
        for cfile, module in ORDER:
            path = self.crate / "src" / f"{module}.rs"
            cur = path.read_text()
            ph = placeholders(cur)
            if not ph:
                continue
            fns = sorted({f for f, _, _ in ph})
            print(f"== complete {module}: {len(ph)} placeholder lines in {', '.join(fns)}", flush=True)
            listing = "\n".join(f"- {f} (line {n}): {l}" for f, n, l in ph)
            ask = (module_prompt(cfile, module) + f"\n\n## Current src/{module}.rs\n```rust\n{cur}```\n\n"
                   f"These functions are not translated completely; they contain placeholder code or comments:\n{listing}\n\n"
                   "Translate each of them completely from the C code above, with the same behaviour as C. "
                   "Keep every other function exactly as it is. Reply with the complete src/"
                   f"{module}.rs in one ```rust block.")
            base_msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": ask}]
            messages, kept, entry = list(base_msgs), False, {"placeholders_before": len(ph), "functions": fns}
            for t in range(1, 5):
                tag = f"p1b/{module}/attempt-{t}"
                code = extract_rust(self.ask(tag, messages, t))
                if code is None:
                    continue
                self.save(f"{tag}/{module}.rs", code)
                if not self.a.no_fixer:
                    code, fixes = mechanical_fix(code, module, self.crate / "src")
                    if fixes:
                        self.save(f"{tag}/fixer.json", json.dumps(fixes, indent=1))
                        self.n_fixes += len(fixes)
                path.write_text(code)
                ok, out = cargo_build(self.crate, release=True)
                self.save(f"{tag}/build.log", out)
                if not ok:
                    messages = base_msgs + [
                        {"role": "assistant", "content": f"```rust\n{code}```"},
                        {"role": "user", "content": "cargo build failed with these errors:\n```\n" + errors_only(out) +
                         "\n```\nFix every error. Reply with the complete corrected src/" + module + ".rs in one ```rust block."}]
                    continue
                after = len(placeholders(code))
                passed = self.golden(binary)["passed"]
                entry.update({"attempt": t, "placeholders_after": after, "passed_before": base, "passed_after": passed})
                if after < len(ph) and passed >= base:
                    kept, base = True, passed
                break
            if not kept:
                path.write_text(cur)
                cargo_build(self.crate, release=True)
            entry["kept"] = kept
            res[module] = entry
            print(f"  {module}: {entry}", flush=True)
            self.save("p1b/summary.json", json.dumps(res, indent=1))
        snap = self.dir / "p1b" / "final-src"
        if snap.exists():
            shutil.rmtree(snap)
        shutil.copytree(self.crate / "src", snap)
        return res

    def phase2(self) -> list[dict]:
        hist = []
        ok, out = cargo_build(self.crate, release=True)
        if not ok:
            self.save("p2/initial-build.log", out)
            print("phase 2 skipped: crate does not build", flush=True)
            return hist
        binary = self.crate / "target" / "release" / "ed"
        res = self.golden(binary)
        best = res["passed"]
        print(f"== phase 2 start: {best}/{res['total']} golden cases pass", flush=True)
        hist.append({"round": 0, "passed": best, "total": res["total"]})
        for rnd in range(1, self.a.test_rounds + 1):
            fails = [c for c in res["cases"] if not c["passed"]]
            if not fails:
                break
            # rotate through failures so one stubborn case does not block the rest
            pick = fails[(rnd - 1) * 3 % len(fails):][:3] or fails[:3]
            report = "\n\n".join(f"### case {c['name']}\n{self.case_text(c['name'])}\n" + "\n".join(c["diffs"])[:3000]
                                   + self.backtrace(c, binary) for c in pick)
            mods = ", ".join(m for _, m in ORDER)
            q = [{"role": "system", "content": SYSTEM},
                 {"role": "user", "content": f"The crate builds, but these test cases differ from the C ed (expected = C, actual = Rust):\n\n{report}\n\n"
                  f"Which one module is most likely responsible? Modules: {mods}. Answer with just the module name."}]
            ans = self.ask(f"p2/round-{rnd}/blame", q).strip().lower()
            module = next((m for _, m in ORDER if m in ans), "main_loop")
            cfile = next(c for c, m in ORDER if m == module)
            cur = (self.crate / "src" / f"{module}.rs").read_text()
            fix = [{"role": "system", "content": SYSTEM},
                   {"role": "user", "content": module_prompt(cfile, module) +
                    f"\n\n## Current src/{module}.rs\n```rust\n{cur}```\n\n## Failing test cases (expected = C, actual = Rust)\n{report}\n\n"
                    f"Fix src/{module}.rs so it behaves like the C code. Reply with the complete file in one ```rust block."}]
            text = self.ask(f"p2/round-{rnd}/fix-{module}", fix)
            code = extract_rust(text)
            entry = {"round": rnd, "module": module, "cases": [c["name"] for c in pick]}
            if code is None:
                entry["result"] = "no code"
                hist.append(entry)
                continue
            self.save(f"p2/round-{rnd}/{module}.rs", code)
            if not self.a.no_fixer:
                code, fixes = mechanical_fix(code, module, self.crate / "src")
                if fixes:
                    self.save(f"p2/round-{rnd}/fixer.json", json.dumps(fixes, indent=1))
                    self.n_fixes += len(fixes)
            (self.crate / "src" / f"{module}.rs").write_text(code)
            ok, out = cargo_build(self.crate, release=True)
            self.save(f"p2/round-{rnd}/build.log", out)
            if not ok:
                (self.crate / "src" / f"{module}.rs").write_text(cur)
                cargo_build(self.crate, release=True)
                entry["result"] = "build failed, reverted"
            else:
                new = self.golden(binary)
                entry["passed"] = new["passed"]
                if new["passed"] > best:
                    best, res = new["passed"], new
                    entry["result"] = "kept"
                else:
                    (self.crate / "src" / f"{module}.rs").write_text(cur)
                    cargo_build(self.crate, release=True)
                    entry["result"] = "no improvement, reverted"
            print(f"  round {rnd}: {module} -> {entry.get('passed')} ({entry['result']}); best {best}", flush=True)
            hist.append(entry)
            self.save("p2/history.json", json.dumps(hist, indent=1))
        snap = self.dir / "p2" / "final-src"
        if snap.exists():
            shutil.rmtree(snap)
        shutil.copytree(self.crate / "src", snap)
        return hist

    @staticmethod
    def backtrace(c: dict, binary: Path) -> str:
        """For a case that panicked, rerun it with RUST_BACKTRACE=1 and return
        the crate's own frames, so the model sees where the panic came from."""
        if not any("panicked at" in d for d in c["diffs"]):
            return ""
        sys.path.insert(0, str(ROOT))
        from harness.core import Case as HCase, run as hrun
        d = json.loads((ROOT / "golden" / f"{c['name']}.json").read_text())["case"]
        r = hrun(binary, HCase.from_json(d), env_extra={"RUST_BACKTRACE": "1"})
        lines = r.stderr.decode("utf-8", "replace").splitlines()
        keep = []
        for i, l in enumerate(lines):
            if "panicked at" in l or (i == 1 and keep):
                keep.append(l)
            elif re.match(r"\s*\d+: .*\bed::", l) and not re.search(r"\b(core|alloc|std)::", l.split(":", 1)[1].split("<", 1)[0]):
                frame = l.strip()
                nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
                m = re.search(r"(src/\w+\.rs:\d+)", nxt)
                keep.append(frame + (f"  ({m.group(1)})" if m else ""))
        return "\nBacktrace (crate frames only):\n```\n" + "\n".join(keep[:30]) + "\n```\n" if keep else ""

    @staticmethod
    def case_text(name: str) -> str:
        d = json.loads((ROOT / "golden" / f"{name}.json").read_text())["case"]
        stdin = d["stdin"] if isinstance(d["stdin"], str) else "<binary>"
        return f"command line: ed {' '.join(d['args'])}\nstdin is a {d['mode']}; script:\n```\n{stdin[:1500]}```"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="llm.translate")
    ap.add_argument("--run", required=True)
    ap.add_argument("--model", default="qwen3-coder:30b")
    ap.add_argument("--host", default="http://127.0.0.1:11436")
    ap.add_argument("--num-ctx", type=int, default=49152)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--compile-tries", type=int, default=6)
    ap.add_argument("--test-rounds", type=int, default=20)
    ap.add_argument("--no-feedback", action="store_true")
    ap.add_argument("--only-phase2", action="store_true")
    ap.add_argument("--complete", action="store_true", help="run phase 1b (placeholder completion) before phase 2")
    ap.add_argument("--only-complete", action="store_true", help="run phase 1b and stop")
    ap.add_argument("--no-fixer", action="store_true", help="disable the mechanical self.<state>.<method>() fixer")
    ap.add_argument("--resume", action="store_true", help="keep modules that already build in the run's crate")
    a = ap.parse_args(argv)
    r = Run(a)
    t0 = time.time()
    summary = {"args": vars(a)}
    if not a.only_phase2:
        summary["phase1"] = r.phase1()
    if a.complete:
        summary["phase1b"] = r.complete()
    if not a.no_feedback and not a.only_complete:
        summary["phase2"] = r.phase2()
    else:
        ok, out = cargo_build(r.crate, release=True)
        r.save("nofb-release-build.log", out)
        summary["nofb_builds"] = ok
        if ok:
            res = r.golden(r.crate / "target" / "release" / "ed")
            summary["nofb_passed"] = res["passed"]
    summary["llm_calls"] = r.n_calls
    summary["mechanical_fixes"] = r.n_fixes
    summary["minutes"] = round((time.time() - t0) / 60, 1)
    r.save("summary.json", json.dumps(summary, indent=1))
    print(json.dumps({k: v for k, v in summary.items() if k != "args"}, indent=1)[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
