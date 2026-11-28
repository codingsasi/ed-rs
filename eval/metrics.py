"""Evaluation (FR5): one table of metrics for every implementation.

    python -m eval.metrics                 # all implementations that exist
    python -m eval.metrics --fuzz-n 2000   # quicker

For each implementation: golden cases passed (upstream / ours), differences
in N random scripts against the C ed, interactive pty scenarios passed,
`unsafe` count, clippy warnings, lines of Rust, and (for ed-rs) hand edits
relative to the last LLM output. Writes eval/results.json and eval/results.md.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "eval"
PY = sys.executable
CONTRACT = ROOT / "rust" / "contract"
VENDOR = ROOT / "rust" / "vendor"
C_ED = ROOT / "build" / "c-plain" / "ed"


def impls(run: str) -> list[dict]:
    r = ROOT / "llm" / "runs"
    R = r / run
    return [
        {"name": "C2Rust (rule-based)", "key": "c2rust", "crate": ROOT / "baseline" / "c2rust", "bin": "ed"},
        {"name": "LLM, no feedback (one attempt per file)", "key": "llm-nofb", "src": r / "nofb" / "crate" / "src"},
        {"name": "LLM + compile feedback (phase 1 output; 4 modules still stubs)", "key": "llm-p1", "src": R / "p1" / "final-src"},
        {"name": "LLM + compile feedback + H1-H4 (minimum hand edits to build)", "key": "llm-p1-hand", "src": R / "hand-src"},
        {"name": "+ phase 1b completion + H5-H6", "key": "llm-p1b", "src": R / "pre-p2-src"},
        {"name": "+ phase 2 test feedback", "key": "llm-p2", "src": R / "p2" / "final-src"},
        {"name": "ed-rs (final, after repair track H7-H21)", "key": "ed-rs", "crate": ROOT / "rust" / "ed-rs", "bin": "ed",
         "llm_src": R / "pre-p2-src"},
    ]


def snapshot_crate(key: str, src: Path) -> Path:
    """Build a crate from a saved src/ directory using the contract Cargo.toml."""
    crate = EVAL / "builds" / key
    if crate.exists():
        shutil.rmtree(crate)
    (crate / ".cargo").mkdir(parents=True)
    shutil.copytree(src, crate / "src")
    shutil.copy(CONTRACT / "Cargo.toml", crate)
    shutil.copy(CONTRACT / "Cargo.lock", crate)
    (crate / ".cargo" / "config.toml").write_text(
        f'[source.crates-io]\nreplace-with = "vendored"\n[source.vendored]\ndirectory = "{VENDOR}"\n[net]\noffline = true\n')
    return crate


def sh(cmd, cwd=ROOT, timeout=3600):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def rust_files(crate: Path) -> list[Path]:
    return sorted(p for p in (crate / "src").rglob("*.rs")) + sorted(crate.glob("*.rs"))


def strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def count_unsafe(crate: Path) -> dict:
    blocks = fns = 0
    for p in rust_files(crate):
        s = strip_comments(p.read_text(errors="replace"))
        fns += len(re.findall(r"\bunsafe\s+(?:extern\s+\"C\"\s+)?fn\b", s))
        blocks += len(re.findall(r"\bunsafe\s*\{", s))
    return {"unsafe_blocks": blocks, "unsafe_fns": fns}


def loc(crate: Path) -> int:
    n = 0
    for p in rust_files(crate):
        n += sum(1 for l in strip_comments(p.read_text(errors="replace")).splitlines() if l.strip())
    return n


def clippy(crate: Path) -> int | None:
    """Clippy warnings that carry a lint code. A crate that pins its own toolchain
    (the C2Rust output pins a 2023 nightly) is checked in the ed-rs-c2rust image."""
    if (crate / "rust-toolchain.toml").exists():
        import os
        rel = crate.resolve().relative_to(ROOT)
        p = sh(["docker", "run", "--rm", "--network", "none", "-u", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp",
                "-v", f"{ROOT}:/work:z", "-w", f"/work/{rel}", "ed-rs-c2rust", "sh", "-c",
                "touch lib.rs; cargo clippy --release --offline --message-format json 2>/dev/null"])
    else:
        p = sh(["cargo", "clippy", "--release", "--offline", "--message-format", "json", "--quiet"], cwd=crate)
    if p.returncode not in (0, 101):
        return None
    n = 0
    for line in p.stdout.splitlines():
        try:
            m = json.loads(line)
        except json.JSONDecodeError:
            continue
        if m.get("reason") == "compiler-message" and m["message"]["level"] == "warning" and m["message"].get("code"):
            n += 1
    return n


def hand_edits(llm_src: Path, final_crate: Path) -> dict:
    """Lines changed from llm_src to final_crate/src (files only in the final count as added)."""
    added = removed = files = 0
    per_file = {}
    names = sorted({p.name for p in llm_src.glob("*.rs")} | {p.name for p in (final_crate / "src").glob("*.rs")})
    for name in names:
        p, q = llm_src / name, final_crate / "src" / name
        if not q.exists():
            continue
        if not p.exists():
            n = len(q.read_text().splitlines())
            files += 1
            added += n
            per_file[name] = {"added": n, "removed": 0, "new": True}
            continue
        a, b = p.read_text().splitlines(), q.read_text().splitlines()
        d = [l for l in difflib.unified_diff(a, b, lineterm="", n=0) if not l.startswith(("---", "+++", "@@"))]
        ad = sum(1 for l in d if l.startswith("+"))
        rm = sum(1 for l in d if l.startswith("-"))
        if ad or rm:
            files += 1
            per_file[name] = {"added": ad, "removed": rm, "llm_lines": len(a)}
        added += ad
        removed += rm
    return {"files": files, "lines_added": added, "lines_removed": removed, "per_file": per_file}


def evaluate(im: dict, fuzz_n: int, seed: int) -> dict:
    out = {"name": im["name"], "key": im["key"]}
    if "src" in im:
        if not im["src"].exists():
            out["missing"] = True
            return out
        crate = snapshot_crate(im["key"], im["src"])
        binary = crate / "target" / "release" / "ed"
    else:
        crate = im["crate"]
        if not crate.exists():
            out["missing"] = True
            return out
        binary = crate / "target" / "release" / im["bin"]
    if (crate / "rust-toolchain.toml").exists():
        b = subprocess.CompletedProcess([], 0 if binary.exists() else 1, "", "")  # built by baseline/c2rust/build.sh
    else:
        b = sh(["cargo", "build", "--release", "--offline", "--quiet"], cwd=crate)
    out["builds"] = b.returncode == 0 and binary.exists()
    out["loc"] = loc(crate)
    out.update(count_unsafe(crate))
    if not out["builds"]:
        out["build_errors"] = sum(1 for l in b.stderr.splitlines() if l.startswith("error"))
        return out
    out["clippy_warnings"] = clippy(crate)
    rep = EVAL / f"check-{im['key']}.json"
    sh([PY, "-m", "harness", "check", "--ed", str(binary), "-q", "--json", str(rep)])
    r = json.loads(rep.read_text())
    out["golden_passed"], out["golden_total"] = r["passed"], r["total"]
    for src in ("upstream", "ours"):
        cs = [c for c in r["cases"] if c["source"] == src]
        out[f"golden_{src}"] = f"{sum(c['passed'] for c in cs)}/{len(cs)}"
    frep = EVAL / f"fuzz-{im['key']}.json"
    sh([PY, "-m", "harness.fuzz", "--a", str(C_ED), "--b", str(binary), "-n", str(fuzz_n), "--seed", str(seed),
        "-j", "12", "--max-findings", "20", "--out", str(ROOT / "findings" / im["key"]), "--json", str(frep)])
    f = json.loads(frep.read_text())
    out["fuzz_n"], out["fuzz_differ"] = f["n"], f["differ"]
    env_cmd = f"ED_BIN={binary} {PY} -m pytest tests/test_interactive.py -o addopts= -p no:xdist -k matches_c"
    p = subprocess.run(env_cmd, shell=True, cwd=ROOT, capture_output=True, text=True, timeout=600)
    m_pass = re.search(r"(\d+) passed", p.stdout)
    m_fail = re.search(r"(\d+) failed", p.stdout)
    out["pty_passed"] = int(m_pass.group(1)) if m_pass else 0
    out["pty_total"] = out["pty_passed"] + (int(m_fail.group(1)) if m_fail else 0)
    if "llm_src" in im and im["llm_src"].exists():
        out["hand_edits"] = hand_edits(im["llm_src"], crate)
    return out


def table(rows: list[dict]) -> str:
    head = ["Implementation", "Builds", "Golden (all)", "Upstream", "Ours", "Fuzz diffs", "PTY",
            "unsafe blocks", "unsafe fns", "Clippy", "Rust LoC", "Hand edits (+/-)"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in rows:
        if r.get("missing"):
            continue
        he = r.get("hand_edits")
        cells = [
            r["name"], "yes" if r.get("builds") else f"no ({r.get('build_errors', '?')} errors)",
            f"{r['golden_passed']}/{r['golden_total']}" if "golden_passed" in r else "n/a",
            r.get("golden_upstream", "n/a"), r.get("golden_ours", "n/a"),
            f"{r['fuzz_differ']}/{r['fuzz_n']}" if "fuzz_n" in r else "n/a",
            f"{r['pty_passed']}/{r['pty_total']}" if "pty_total" in r else "n/a",
            str(r["unsafe_blocks"]), str(r["unsafe_fns"]), str(r.get("clippy_warnings", "n/a")), str(r["loc"]),
            f"+{he['lines_added']}/-{he['lines_removed']} in {he['files']} files" if he else "n/a",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="eval.metrics")
    ap.add_argument("--run", default="run1")
    ap.add_argument("--fuzz-n", type=int, default=10000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--only", help="comma-separated keys")
    a = ap.parse_args(argv)
    EVAL.mkdir(exist_ok=True)
    sel = impls(a.run)
    if a.only:
        keys = set(a.only.split(","))
        sel = [i for i in sel if i["key"] in keys]
    rows = []
    for im in sel:
        print("evaluating", im["name"], flush=True)
        rows.append(evaluate(im, a.fuzz_n, a.seed))
        print("  ", {k: v for k, v in rows[-1].items() if k not in ("name",)}, flush=True)
    prev = {}
    rj = EVAL / "results.json"
    if a.only and rj.exists():
        prev = {r["key"]: r for r in json.loads(rj.read_text())["rows"]}
    for r in rows:
        prev[r["key"]] = r
    order = [i["key"] for i in impls(a.run)]
    allrows = [prev[k] for k in order if k in prev]
    rj.write_text(json.dumps({"fuzz_seed": a.seed, "rows": allrows}, indent=1))
    (EVAL / "results.md").write_text(
        f"# Results\n\nGenerated by `python -m eval.metrics`. Fuzz: {a.fuzz_n} scripts, seed {a.seed}, "
        "against `build/c-plain/ed`.\n\n" + table(allrows))
    print(table(allrows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
