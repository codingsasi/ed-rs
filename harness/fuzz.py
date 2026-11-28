"""Grammar-based differential fuzzer (FR4).

    python -m harness.fuzz --a build/c-plain/ed --b path/to/ed-rs -n 10000 --seed 1

Generates random ed scripts from a small grammar of ed commands, runs both
implementations on each, and for every script whose observable behaviour
differs, shrinks it to a minimal script (line-based delta debugging) and saves
it under findings/. The same seed always gives the same scripts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .core import DEFAULT_FILES, ROOT, Case, compare, dump, run

WORDS = ["the", "law", "of", "nature", "society", "e", "a", "an", "^", "$", ".", "[a-z]*",
         "[[:upper:]]", "\\(o\\)", "x*", "and", "no", "th.", "in$", "^T", "s"]
ERE_WORDS = ["(law|nature)", "e{2}", "a+n", "o?f", "[aeiou]+", "(the) (two)"]
TEXT = ["hello", "world", "", "law and order", "the end", "x", "  spaced  ", "\ttab", "."]
FILES = ["out1", "out2", "test.txt", "empty", "nx"]
ARGSETS = [["-s", "test.txt"], ["test.txt"], ["-s"], ["-sl", "test.txt"], ["-E", "-s", "test.txt"],
           ["-v", "-s", "test.txt"], ["-s", "test.bin"], ["-G", "-s", "test.txt"], ["-r", "-s", "test.txt"]]


def _addr(r: random.Random, ere: bool) -> str:
    k = r.random()
    if k < 0.30:
        return str(r.randint(0, 16))
    if k < 0.40:
        return r.choice([".", "$", "+", "-", "^", "++", "-2", "+3", "$-1"])
    if k < 0.50:
        return f"/{_re(r, ere)}/"
    if k < 0.55:
        return f"?{_re(r, ere)}?"
    if k < 0.60:
        return "'" + r.choice("ab")
    return ""


def _range(r: random.Random, ere: bool) -> str:
    k = r.random()
    if k < 0.35:
        return _addr(r, ere)
    if k < 0.75:
        return _addr(r, ere) + r.choice([",", ";"]) + _addr(r, ere)
    return r.choice([",", "%", ";", ""])


def _re(r: random.Random, ere: bool) -> str:
    pool = WORDS + (ERE_WORDS if ere else [])
    return r.choice(pool) if r.random() < 0.85 else ""


def _text(r: random.Random) -> list[str]:
    return [r.choice(TEXT) for _ in range(r.randint(0, 3))] + ["."]


def _suffix(r: random.Random) -> str:
    return r.choice(["", "", "", "p", "n", "l"])


def gen_command(r: random.Random, ere: bool, depth: int = 0) -> list[str]:
    c = r.choice("aicdpnljmtkuswWreEfgvGVzxyhH=#q") if r.random() < 0.97 else r.choice(["Q", "wq", "!echo hi", "@"])
    rng = _range(r, ere)
    if c in "aic":
        return [rng + c + _suffix(r)] + _text(r)
    if c in "dpnljxy":
        return [rng + c + _suffix(r)]
    if c in "mt":
        return [rng + c + _addr(r, ere) + _suffix(r)]
    if c == "k":
        return [_addr(r, ere) + "k" + r.choice("ab")]
    if c == "s":
        if r.random() < 0.1:
            return [rng + "s" + r.choice(["", "g", "p", "3"])]
        d = r.choice("/|,")
        rep = r.choice(["X", "&&", "\\1", "%", "", "<&>", "\\n", "a\\\nb"])
        flags = "".join(r.sample(["g", "p", "2", "I", "n", "l"], r.randint(0, 2)))
        return [f"{rng}s{d}{_re(r, ere)}{d}{rep}{d}{flags}"]
    if c in "wWreE":
        return [(rng if c in "wWr" else "") + c + r.choice(["", " " + r.choice(FILES)])]
    if c == "f":
        return ["f" + r.choice(["", " " + r.choice(FILES)])]
    if c in "gvGV":
        if depth > 0:
            return ["p"]
        sub = gen_command(r, ere, depth + 1)
        if c in "GV":
            return [f"{rng}{c}/{_re(r, ere)}/"] + [r.choice(["p", "", "&", "s/e/E/"]) for _ in range(3)]
        if len(sub) > 1 or r.random() < 0.2:
            return [f"{rng}{c}/{_re(r, ere)}/{_suffix(r)}"]
        return [f"{rng}{c}/{_re(r, ere)}/{sub[0]}"]
    if c == "z":
        return [_addr(r, ere) + "z" + r.choice(["", "1", "3"])]
    if c in "hH=#":
        return [(rng if c == "=" else "") + c]
    if c == "q":
        return [r.choice(["q", "Q"])]
    return [c]


def gen_case(seed: int) -> Case:
    r = random.Random(seed)
    args = r.choice(ARGSETS)
    ere = "-E" in args
    lines: list[str] = []
    for _ in range(r.randint(1, 12)):
        lines += gen_command(r, ere)
    stdin = ("\n".join(lines) + "\n").encode()
    return Case(f"fuzz-{seed}", list(args), stdin, ("file" if r.random() < 0.25 else "pipe"), dict(DEFAULT_FILES), "fuzz")


def differs(a: str, b: str, case: Case) -> list[str]:
    return compare(run(a, case, timeout=5), run(b, case, timeout=5))


def minimize(a: str, b: str, case: Case) -> Case:
    """Line-based ddmin: drop chunks of stdin lines while the difference persists."""
    lines = case.stdin.decode().splitlines(keepends=True)

    def still(ls):
        c = Case(case.name, case.args, "".join(ls).encode(), case.mode, case.files, case.source)
        return bool(differs(a, b, c))

    n = 2
    while len(lines) >= 2:
        chunk = max(1, len(lines) // n)
        reduced = False
        for i in range(0, len(lines), chunk):
            trial = lines[:i] + lines[i + chunk:]
            if trial and still(trial):
                lines, n, reduced = trial, max(n - 1, 2), True
                break
        if not reduced:
            if chunk == 1:
                break
            n = min(len(lines), n * 2)
    return Case(case.name, case.args, "".join(lines).encode(), case.mode, case.files, case.source)


def _work(job):
    a, b, seed = job
    case = gen_case(seed)
    d = differs(a, b, case)
    return seed, bool(d)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="harness.fuzz")
    ap.add_argument("--a", default=str(ROOT / "build" / "c-plain" / "ed"), help="reference implementation (C ed)")
    ap.add_argument("--b", help="implementation under test")
    ap.add_argument("-n", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("-j", "--jobs", type=int, default=8)
    ap.add_argument("--out", default=str(ROOT / "findings"))
    ap.add_argument("--max-findings", type=int, default=50)
    ap.add_argument("--json", help="write a summary JSON here")
    ap.add_argument("--show", type=int, help="print the script for one seed and exit")
    a = ap.parse_args(argv)

    if a.show is not None:
        c = gen_case(a.show)
        print(c.args, c.mode)
        sys.stdout.write(c.stdin.decode())
        return 0

    base = a.seed * 1_000_000
    jobs = [(a.a, a.b, base + i) for i in range(a.n)]
    with ProcessPoolExecutor(a.jobs) as ex:
        results = list(ex.map(_work, jobs, chunksize=16))
    bad = [s for s, d in results if d]
    print(f"{a.n - len(bad)}/{a.n} random scripts identical, {len(bad)} differ")

    out = Path(a.out)
    seen: set[str] = set()
    saved = []
    for seed in bad[: a.max_findings]:
        m = minimize(a.a, a.b, gen_case(seed))
        key = hashlib.sha1(json.dumps([m.args, m.mode, m.stdin.decode()]).encode()).hexdigest()[:10]
        if key in seen:
            continue
        seen.add(key)
        out.mkdir(parents=True, exist_ok=True)
        diffs = differs(a.a, a.b, m)
        (out / f"{key}.json").write_text(dump({"seed": seed, "case": m.to_json(), "diffs": diffs}))
        saved.append({"key": key, "seed": seed, "args": m.args, "mode": m.mode, "script": m.stdin.decode()})
        print(f"--- finding {key} (seed {seed}) args={m.args} mode={m.mode}")
        sys.stdout.write(m.stdin.decode())
    if a.json:
        Path(a.json).write_text(json.dumps({"n": a.n, "seed": a.seed, "differ": len(bad),
                                            "differing_seeds": bad, "minimized": saved}, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
