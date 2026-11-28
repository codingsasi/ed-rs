"""Interactive behaviour on a terminal (part of the manual checklist, automated).

Runs the C ed and ED_BIN under a pseudo-terminal, sends keystrokes and
signals with pauses in between, and compares the transcripts and the files
left behind. Skipped when ED_BIN is the C ed itself.

    ED_BIN=rust/ed-rs/target/release/ed pytest tests/test_interactive.py -v
"""

from __future__ import annotations

import os
import pty
import select
import shutil
import signal
import tempfile
import time
from pathlib import Path

import pytest

from harness.core import DEFAULT_FILES, ROOT

C_ED = ROOT / "build" / "c-plain" / "ed"
ED_BIN = Path(os.environ.get("ED_BIN", str(C_ED))).resolve()

# Each step: bytes to type, or ("signal", SIGNUM), or ("sleep", seconds)
SCENARIOS = {
    "prompt": (["-p", "*", "test.txt"], [b"1p\n", b"P\n", b"2p\n", b"q\n"]),
    "error-keeps-going": (["test.txt"], [b"99p\n", b"h\n", b"1p\n", b"q\n"]),
    "quit-modified-twice": (["test.txt"], [b"1d\n", b"q\n", b"q\n"]),
    "sigint-at-prompt": (["-p", "> ", "test.txt"], [("signal", signal.SIGINT), b"h\n", b"1p\n", b"q\n"]),
    "sigint-in-append": (["test.txt"], [b"a\n", b"partial\n", ("signal", signal.SIGINT), b"$p\n", b"Q\n"]),
    "sighup-saves": (["test.txt"], [b"1d\n", ("signal", signal.SIGHUP)]),
    "shell-bang-prompt": (["test.txt"], [b"!echo hi\n", b"q\n"]),
    "ctrl-d-exits": (["-s", "test.txt"], [b"1p\n", b"\x04"]),
    "list-uses-width": (["-s", "test.bin"], [b"1l\n", b"q\n"]),
    "z-uses-window": (["-s", "test.txt"], [b"1z\n", b"q\n"]),
}


def run_pty(binary: Path, args: list[str], steps) -> tuple[bytes, int, dict[str, bytes]]:
    tmp = Path(tempfile.mkdtemp(prefix="edpty-"))
    try:
        for n, d in DEFAULT_FILES.items():
            (tmp / n).write_bytes(d)
        exe = str(binary.resolve())
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(tmp)
            env = {"LC_ALL": "C", "PATH": "/usr/bin:/bin", "HOME": str(tmp), "TERM": "dumb",
                   "LINES": "10", "COLUMNS": "40"}
            os.execve(exe, ["ed", *args], env)
        out = bytearray()

        def drain(t=0.25):
            end = time.time() + t
            while time.time() < end:
                r, _, _ = select.select([fd], [], [], 0.05)
                if r:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        return
                    if not chunk:
                        return
                    out.extend(chunk)

        drain(0.4)
        for s in steps:
            if isinstance(s, tuple) and s[0] == "signal":
                os.kill(pid, s[1])
            elif isinstance(s, tuple) and s[0] == "sleep":
                time.sleep(s[1])
            else:
                os.write(fd, s)
            drain()
        deadline = time.time() + 3
        status = None
        while time.time() < deadline:
            wpid, st = os.waitpid(pid, os.WNOHANG)
            if wpid:
                status = os.waitstatus_to_exitcode(st)
                break
            drain(0.1)
        if status is None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            status = -999
        drain(0.1)
        os.close(fd)
        files = {p.name: p.read_bytes() for p in tmp.iterdir() if p.is_file()}
        return bytes(out), status, files
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.mark.skipif(ED_BIN.resolve() == C_ED.resolve(), reason="set ED_BIN to the implementation under test")
@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_interactive_matches_c(name):
    args, steps = SCENARIOS[name]
    exp = run_pty(C_ED, args, steps)
    act = run_pty(ED_BIN, args, steps)
    assert act[1] == exp[1], f"exit status {act[1]} != {exp[1]}"
    assert act[0] == exp[0], f"transcript differs:\nexpected {exp[0]!r}\nactual   {act[0]!r}"
    assert act[2] == exp[2], f"files differ: {sorted(act[2])} vs {sorted(exp[2])}"


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_c_is_deterministic(name):
    """The C ed must give the same transcript twice, or the scenario is useless."""
    args, steps = SCENARIOS[name]
    a = run_pty(C_ED, args, steps)
    b = run_pty(C_ED, args, steps)
    assert a == b
