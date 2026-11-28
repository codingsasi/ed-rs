"""Run an ed implementation on one test case and capture everything it does.

A case is a command line, a stdin script and a set of starting files. Each
run happens in a fresh temporary directory, so the observable behaviour is:
stdout, stderr, exit code, and the full set of files left in the directory.
Both implementations are invoked with argv[0] = "ed" so that messages which
include the program name are comparable.
"""

from __future__ import annotations

import base64
import difflib
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"

# Files every case starts with, matching upstream testsuite/check.sh.
DEFAULT_FILES = {
    "test.txt": (FIXTURES / "test.txt").read_bytes(),
    "test.bin": (FIXTURES / "test.bin").read_bytes(),
    "empty": b"",
}

STDIN_NAME = ".stdin"  # stdin file for mode "file"; excluded from snapshots


@dataclass
class Case:
    name: str
    args: list[str]
    stdin: bytes = b""
    mode: str = "file"  # "file": stdin is a regular file; "pipe": stdin is a pipe
    files: dict[str, bytes] = field(default_factory=lambda: dict(DEFAULT_FILES))
    source: str = "ours"  # "upstream" or "ours" or "fuzz"

    def to_json(self) -> dict:
        return {
            "name": self.name,
            "args": self.args,
            "stdin": _enc(self.stdin),
            "mode": self.mode,
            "files": {k: _enc(v) for k, v in sorted(self.files.items())},
            "source": self.source,
        }

    @classmethod
    def from_json(cls, d: dict) -> "Case":
        return cls(
            name=d["name"],
            args=list(d["args"]),
            stdin=_dec(d["stdin"]),
            mode=d.get("mode", "file"),
            files={k: _dec(v) for k, v in d["files"].items()},
            source=d.get("source", "ours"),
        )


@dataclass
class Result:
    stdout: bytes
    stderr: bytes
    exit_code: int
    files: dict[str, bytes]
    timed_out: bool = False

    def to_json(self) -> dict:
        return {
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "stdout": _enc(self.stdout),
            "stderr": _enc(self.stderr),
            "files": {k: _enc(v) for k, v in sorted(self.files.items())},
        }

    @classmethod
    def from_json(cls, d: dict) -> "Result":
        return cls(
            stdout=_dec(d["stdout"]),
            stderr=_dec(d["stderr"]),
            exit_code=d["exit_code"],
            files={k: _dec(v) for k, v in d["files"].items()},
            timed_out=d.get("timed_out", False),
        )


def _enc(b: bytes):
    """Store bytes as text when they are valid UTF-8, else as base64."""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return {"base64": base64.b64encode(b).decode("ascii")}


def _dec(v) -> bytes:
    if isinstance(v, dict):
        return base64.b64decode(v["base64"])
    return v.encode("utf-8")


def _snapshot(d: Path) -> dict[str, bytes]:
    out = {}
    for p in sorted(d.rglob("*")):
        rel = p.relative_to(d).as_posix()
        if rel == STDIN_NAME:
            continue
        if p.is_symlink():
            out[rel] = b"<symlink>" + os.readlink(p).encode()
        elif p.is_file():
            out[rel] = p.read_bytes()
        elif p.is_dir():
            out[rel + "/"] = b""
    return out


def run(ed_bin: str | Path, case: Case, timeout: float = 10.0, env_extra: dict | None = None) -> Result:
    ed_bin = str(Path(ed_bin).resolve())
    tmp = Path(tempfile.mkdtemp(prefix="edcase-"))
    try:
        for name, data in case.files.items():
            p = tmp / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        env = {
            "LC_ALL": "C",
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp),
            "TERM": "dumb",
            **(env_extra or {}),
        }
        kwargs = dict(
            executable=ed_bin,
            cwd=tmp,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
        timed_out = False
        try:
            if case.mode == "pipe":
                cp = subprocess.run(["ed", *case.args], input=case.stdin, **kwargs)
            else:
                sp = tmp / STDIN_NAME
                sp.write_bytes(case.stdin)
                with open(sp, "rb") as fin:
                    cp = subprocess.run(["ed", *case.args], stdin=fin, **kwargs)
            stdout, stderr, code = cp.stdout, cp.stderr, cp.returncode
        except subprocess.TimeoutExpired as e:
            stdout, stderr, code, timed_out = e.stdout or b"", e.stderr or b"", -9, True
        return Result(stdout, stderr, code, _snapshot(tmp), timed_out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def compare(expected: Result, actual: Result) -> list[str]:
    """Return a list of human-readable differences (empty when identical)."""
    diffs: list[str] = []
    if expected.timed_out != actual.timed_out:
        diffs.append(f"timed_out: expected {expected.timed_out}, got {actual.timed_out}")
    if expected.exit_code != actual.exit_code:
        diffs.append(f"exit code: expected {expected.exit_code}, got {actual.exit_code}")
    for label, a, b in (("stdout", expected.stdout, actual.stdout), ("stderr", expected.stderr, actual.stderr)):
        if a != b:
            diffs.append(f"{label} differs:\n" + _udiff(a, b, label))
    names = sorted(set(expected.files) | set(actual.files))
    for n in names:
        if n not in actual.files:
            diffs.append(f"file {n}: missing")
        elif n not in expected.files:
            diffs.append(f"file {n}: unexpected")
        elif expected.files[n] != actual.files[n]:
            diffs.append(f"file {n} differs:\n" + _udiff(expected.files[n], actual.files[n], n))
    return diffs


def _udiff(a: bytes, b: bytes, label: str, limit: int = 40) -> str:
    al = a.decode("utf-8", "backslashreplace").splitlines(keepends=True)
    bl = b.decode("utf-8", "backslashreplace").splitlines(keepends=True)
    lines = list(difflib.unified_diff(al, bl, f"expected/{label}", f"actual/{label}", n=2))
    if len(lines) > limit:
        lines = lines[:limit] + [f"... ({len(lines) - limit} more diff lines)\n"]
    return "".join(lines)


def dump(obj) -> str:
    return json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=False) + "\n"
