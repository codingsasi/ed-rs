"""Live demo: the local LLM converts one whole C program to Rust.

    python -m llm.convert                              # demo/sha256/sha256sum.c
    python -m llm.convert path/to/prog.c --cases path/to/cases.json

Steps: build the C program, ask the model for a Rust version (its reasoning and
reply are streamed), build it with rustc, then run both programs on the same
cases and compare stdout, stderr and exit status. Compiler errors, or the first
case that differs, go back to the model (--tries attempts in all).

The Rust build keeps overflow checks on, so arithmetic that C wraps silently
must be written as wrapping arithmetic in Rust, or the program panics.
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

DIM, BOLD, GREEN, RED, RESET = "\033[2m", "\033[1m", "\033[32m", "\033[31m", "\033[0m"


def step(n, text):
    print(f"\n{BOLD}== {n}. {text}{RESET}", flush=True)


def stream_chat(messages, model, host, num_ctx, seed, temperature, think=None, num_predict=32768, timeout=7200):
    """Same as llm.repair.chat, but streams the reasoning (dim) and the reply to the terminal."""
    body = {"model": model, "messages": messages, "stream": True,
            "options": {"num_ctx": num_ctx, "seed": seed, "temperature": temperature, "num_predict": num_predict}}
    if think:
        body["think"] = think
    req = urllib.request.Request(f"{host}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t = time.time()
    thinking, content, last, mode = [], [], {}, None
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for line in r:
            if not line.strip():
                continue
            d = json.loads(line)
            m = d.get("message", {})
            if m.get("thinking"):
                if mode != "think":
                    print(f"\n{DIM}[model reasoning]{RESET}\n{DIM}", end="")
                    mode = "think"
                print(m["thinking"], end="", flush=True)
                thinking.append(m["thinking"])
            if m.get("content"):
                if mode != "reply":
                    print(f"{RESET}\n\n{BOLD}[model reply]{RESET}\n", end="")
                    mode = "reply"
                print(m["content"], end="", flush=True)
                content.append(m["content"])
            if d.get("done"):
                last = d
    print(RESET, flush=True)
    last["message"] = {"role": "assistant", "content": "".join(content), "thinking": "".join(thinking)}
    last["_seconds"] = round(time.time() - t, 1)
    return last



ROOT = Path(__file__).resolve().parent.parent

PROMPT = """Translate this C program to Rust.

Rules:
- One file, `main.rs`, using only the Rust standard library.
- No `unsafe`.
- The same behaviour as the C program: command-line arguments, stdout, stderr and exit status, byte for byte.
- Write it the way a Rust programmer would, not as C in Rust syntax.

Answer with the complete file in one ```rust code block.

```c
{source}
```
"""


def load_cases(path: Path) -> list[dict]:
    cases = json.loads(path.read_text())
    for c in cases:
        if "stdin_repeat" in c:
            text, n = c["stdin_repeat"]
            c["input"] = (text * n).encode()
        else:
            c["input"] = c.get("stdin", "").encode()
    return cases


def run(binary: Path, case: dict, cwd: Path):
    p = subprocess.run([str(binary), *case["args"]], input=case["input"], cwd=cwd,
                       capture_output=True, timeout=30)
    return p.stdout, p.stderr, p.returncode


def describe(case: dict) -> str:
    stdin = f"{len(case['input'])} bytes" if len(case["input"]) > 20 else repr(case["input"].decode())
    return f"args {case['args']}, stdin {stdin}"


def compare(c_bin: Path, rs_bin: Path, cases: list[dict], cwd: Path) -> tuple[int, str | None]:
    """Run every case; print one line each. Return (passed, feedback for the first failure)."""
    passed, feedback = 0, None
    for case in cases:
        exp = run(c_bin, case, cwd)
        try:
            act = run(rs_bin, case, cwd)
        except subprocess.TimeoutExpired:
            act = (b"", b"timed out after 30 s", -1)
        diffs = [k for k, a, b in zip(("stdout", "stderr", "exit status"), exp, act) if a != b]
        if not diffs:
            passed += 1
            print(f"   {GREEN}PASS{RESET}  {case['name']}")
            continue
        print(f"   {RED}FAIL{RESET}  {case['name']}: {', '.join(diffs)} differ")
        for k, a, b in zip(("stdout", "stderr", "exit status"), exp, act):
            if a != b:
                print(f"         C:    {a!r:.150}\n         Rust: {b!r:.150}")
        if feedback is None:
            lines = [f"Case `{case['name']}` ({describe(case)}) differs from the C program:"]
            for k, a, b in zip(("stdout", "stderr", "exit status"), exp, act):
                if a != b:
                    lines.append(f"- {k}: C gives {a!r:.600}, Rust gives {b!r:.600}")
            feedback = "\n".join(lines)
    return passed, feedback


def rust_block(text: str) -> str | None:
    blocks = re.findall(r"```rust\s*\n(.*?)```", text, re.S)
    return max(blocks, key=len) if blocks else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="llm.convert")
    ap.add_argument("source", nargs="?", default=str(ROOT / "demo/sha256/sha256sum.c"), help="C file to convert")
    ap.add_argument("--cases", help="JSON list of cases (default: cases.json next to the C file)")
    ap.add_argument("--model", default="gpt-oss:20b")
    ap.add_argument("--host", default="http://127.0.0.1:11434")
    ap.add_argument("--think", default="medium", help="reasoning level: low, medium or high")
    ap.add_argument("--tries", type=int, default=4, help="model replies in all, including fixes")
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args(argv)

    src = Path(a.source).resolve()
    cases = load_cases(Path(a.cases) if a.cases else src.parent / "cases.json")
    out = ROOT / "llm" / "runs" / "convert" / src.stem
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    c_bin, rs_bin, rs_src = out / "c", out / "rust", out / "main.rs"

    step(1, f"The C program: {src.relative_to(ROOT) if src.is_relative_to(ROOT) else src}")
    source = src.read_text()
    print(f"   {len(source.splitlines())} lines of C")
    subprocess.run(["cc", "-O2", "-o", str(c_bin), str(src)], check=True)
    print("   built with cc -O2")

    messages = [{"role": "user", "content": PROMPT.format(source=source)}]
    passed = 0
    for attempt in range(1, a.tries + 1):
        step(f"2.{attempt}", f"The local model ({a.model}, reasoning {a.think}) writes the Rust version"
             if attempt == 1 else "The model fixes its Rust version")
        t = time.time()
        reply = stream_chat(messages, a.model, a.host, 16384, a.seed + attempt, 0.2 if attempt == 1 else 0.6,
                            think=a.think)
        text = reply["message"]["content"]
        (out / f"reply-{attempt}.md").write_text(text)
        print(f"   {DIM}{time.time() - t:.0f}s{RESET}")
        messages.append({"role": "assistant", "content": text})
        code = rust_block(text)
        if code is None:
            messages.append({"role": "user", "content": "There was no ```rust block. Answer with the complete file."})
            continue
        rs_src.write_text(code)

        step(f"3.{attempt}", "rustc -O (overflow checks on)")
        b = subprocess.run(["rustc", "--edition", "2021", "-O", "-C", "overflow-checks=on", "-o", str(rs_bin),
                            str(rs_src)], capture_output=True, text=True)
        if b.returncode != 0:
            errors = [l for l in b.stderr.splitlines() if l.startswith("error")]
            print(f"   {RED}{len(errors)} compile errors{RESET}")
            for l in errors[:5]:
                print(f"   {l}")
            messages.append({"role": "user", "content": "rustc reports these errors:\n\n```\n" + b.stderr[:6000]
                             + "\n```\n\nFix them. Answer with the complete file."})
            continue
        no_comments = re.sub(r"//[^\n]*|/\*.*?\*/", "", code, flags=re.S)
        unsafe = len(re.findall(r"\bunsafe\b", no_comments))
        print(f"   built: {len(code.splitlines())} lines of Rust, {unsafe} unsafe")

        step(f"4.{attempt}", f"Run C and Rust on the same {len(cases)} cases")
        passed, feedback = compare(c_bin, rs_bin, cases, src.parent)
        print(f"\n   {BOLD}{passed}/{len(cases)} cases match the C program{RESET}")
        if feedback is None:
            break
        messages.append({"role": "user", "content": feedback + "\n\nFix the Rust program. Answer with the complete file."})

    print(f"\n   Rust source: {rs_src.relative_to(ROOT)}")
    if rs_bin.exists():
        print(f"   Try it:      echo hello | {rs_bin.relative_to(ROOT)}     (and compare with: echo hello | sha256sum)"
              if src.stem == "sha256sum" else f"   Try it:      {rs_bin.relative_to(ROOT)}")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
