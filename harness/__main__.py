"""Command-line entry point.

  python -m harness record --ed build/c-plain/ed      # write golden/*.json from the C ed
  python -m harness check  --ed path/to/ed-rs         # compare an implementation to golden
  python -m harness diff   --a build/c-plain/ed --b path/to/ed-rs   # live differential run
  python -m harness list                              # list case names
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .cases import all_cases
from .core import ROOT, Case, Result, compare, dump, run

GOLDEN = ROOT / "golden"


def _select(pattern: str | None) -> list[Case]:
    cases = all_cases()
    if pattern:
        rx = re.compile(pattern)
        cases = [c for c in cases if rx.search(c.name)]
    return cases


def cmd_record(a) -> int:
    GOLDEN.mkdir(exist_ok=True)
    cases = _select(a.k)
    with ThreadPoolExecutor(a.jobs) as ex:
        results = list(ex.map(lambda c: run(a.ed, c), cases))
    keep = {c.name for c in cases}
    if not a.k:  # full record: drop golden files for cases that no longer exist
        for p in GOLDEN.glob("*.json"):
            if p.stem not in keep:
                p.unlink()
    for c, r in zip(cases, results):
        (GOLDEN / f"{c.name}.json").write_text(dump({"case": c.to_json(), "result": r.to_json()}))
    timeouts = [c.name for c, r in zip(cases, results) if r.timed_out]
    print(f"recorded {len(cases)} golden files in {GOLDEN.relative_to(ROOT)}")
    if timeouts:
        print("WARNING: timed out:", ", ".join(timeouts))
    return 0


def load_golden(pattern: str | None = None) -> list[tuple[Case, Result]]:
    out = []
    rx = re.compile(pattern) if pattern else None
    for p in sorted(GOLDEN.glob("*.json")):
        if rx and not rx.search(p.stem):
            continue
        d = json.loads(p.read_text())
        out.append((Case.from_json(d["case"]), Result.from_json(d["result"])))
    return out


def cmd_check(a) -> int:
    pairs = load_golden(a.k)
    with ThreadPoolExecutor(a.jobs) as ex:
        actual = list(ex.map(lambda cr: run(a.ed, cr[0]), pairs))
    report = []
    failed = 0
    for (case, exp), act in zip(pairs, actual):
        d = compare(exp, act)
        report.append({"name": case.name, "source": case.source, "passed": not d, "diffs": d})
        if d:
            failed += 1
            if not a.quiet:
                print(f"FAIL {case.name}")
                for line in d:
                    print("   ", line.replace("\n", "\n    "))
    total = len(pairs)
    by_src: dict[str, list[int]] = {}
    for r in report:
        s = by_src.setdefault(r["source"], [0, 0])
        s[0] += r["passed"]
        s[1] += 1
    print(f"{total - failed}/{total} cases match golden "
          + " ".join(f"[{k}: {v[0]}/{v[1]}]" for k, v in sorted(by_src.items())))
    if a.json:
        Path(a.json).write_text(json.dumps({"passed": total - failed, "total": total, "cases": report}, indent=1))
    return 1 if failed else 0


def cmd_diff(a) -> int:
    cases = _select(a.k)
    with ThreadPoolExecutor(a.jobs) as ex:
        ra = list(ex.map(lambda c: run(a.a, c), cases))
        rb = list(ex.map(lambda c: run(a.b, c), cases))
    failed = 0
    for c, x, y in zip(cases, ra, rb):
        d = compare(x, y)
        if d:
            failed += 1
            print(f"DIFF {c.name}")
            for line in d:
                print("   ", line.replace("\n", "\n    "))
    print(f"{len(cases) - failed}/{len(cases)} cases identical")
    return 1 if failed else 0


def cmd_list(a) -> int:
    for c in _select(a.k):
        print(c.name)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="harness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("record", cmd_record), ("check", cmd_check), ("diff", cmd_diff), ("list", cmd_list)):
        p = sub.add_parser(name)
        p.set_defaults(fn=fn)
        p.add_argument("-k", help="regex filter on case names")
        p.add_argument("-j", "--jobs", type=int, default=8)
        if name in ("record", "check"):
            p.add_argument("--ed", required=True)
        if name == "check":
            p.add_argument("--json", help="write a JSON report here")
            p.add_argument("-q", "--quiet", action="store_true")
        if name == "diff":
            p.add_argument("--a", required=True)
            p.add_argument("--b", required=True)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
