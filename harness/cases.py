"""Collect every test case: upstream testsuite plus our characterization cases.

Upstream (tests/upstream, from ed-1.22/testsuite, run the way check.sh runs them):
  * each .ed script: `ed test.txt < script` (stdin is a regular file)
  * each .err script three times: `-s test.txt` (file), `-sl test.txt` (file),
    and `-s test.txt` with the script on a pipe
  * the command-line checks at the top of check.sh
Ours (tests/cases/*.toml): one table per case, see tests/cases/README.md.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from .core import DEFAULT_FILES, ROOT, Case

UPSTREAM = ROOT / "tests" / "upstream"
OURS = ROOT / "tests" / "cases"

BELL = "name_with_bell\x07.txt"

# The command-line checks from the top of upstream check.sh.
CHECK_SH_CLI = [
    ("nx-file", ["-q", "nx_file"], b"", "file"),
    ("plus0", ["-q", "+0", "test.txt"], b"", "file"),
    ("plus-re-nomatch", ["-qs", "+/foobar", "test.txt"], b"", "file"),
    ("plus-bre-nomatch", ["-qs", "+?foobar", "test.txt"], b"", "file"),
    ("plus-re-syntax", ["-qs", "+/[a-z", "test.txt"], b"", "file"),
    ("plus-re-loose", ["-qs", "-l", "+/foobar", "test.txt"], b"", "file"),
    ("plus-re-quit", ["-qs", "+/foobar", "test.txt"], b"q\n", "pipe"),
    ("plus7", ["-s", "+7", "test.txt"], b"p\n", "pipe"),
    ("plus-re-which", ["-s", "+/which", "test.txt"], b"p\n", "pipe"),
    ("plus-bre-which", ["-s", "+?which", "test.txt"], b"p\n", "pipe"),
    ("plus-re-upper", ["-s", "+/[A-Z]", "test.txt"], b"p\n", "pipe"),
    ("plus-bre-upper", ["-s", "+?[A-Z]", "test.txt"], b"p\n", "pipe"),
    (
        "second-e",
        ["-s"],
        b"a\nHello world!\n.\ne test.txt\nf foo.txt\nf\nh\nH\nH\nkx\nl\nn\np\nP\nP\ny\n.z\n"
        b"# comment\n=\n!:\n.\ne test.txt\n8p\n",
        "pipe",
    ),
    ("bell-name", ["-q", BELL], b"q\n", "pipe"),
    ("bell-name-unsafe", ["-q", "--unsafe-names", BELL], b"q\n", "pipe"),
]


def upstream_cases() -> list[Case]:
    cases: list[Case] = []
    for p in sorted(UPSTREAM.glob("*.ed")):
        cases.append(Case(f"up-ed-{p.stem}", ["test.txt"], p.read_bytes(), "file", source="upstream"))
    for p in sorted(UPSTREAM.glob("*.err")):
        s = p.read_bytes()
        cases.append(Case(f"up-err-{p.stem}-file", ["-s", "test.txt"], s, "file", source="upstream"))
        cases.append(Case(f"up-err-{p.stem}-loose", ["-sl", "test.txt"], s, "file", source="upstream"))
        cases.append(Case(f"up-err-{p.stem}-pipe", ["-s", "test.txt"], s, "pipe", source="upstream"))
    for name, args, stdin, mode in CHECK_SH_CLI:
        cases.append(Case(f"up-cli-{name}", args, stdin, mode, source="upstream"))
    return cases


def our_cases() -> list[Case]:
    cases: list[Case] = []
    for p in sorted(OURS.glob("*.toml")):
        data = tomllib.loads(p.read_text())
        for name, t in data.items():
            files = dict(DEFAULT_FILES)
            for fname, content in t.get("files", {}).items():
                files[fname] = content.encode()
            cases.append(
                Case(
                    name=f"{p.stem}-{name}",
                    args=t.get("args", ["-s", "test.txt"]),
                    stdin=t.get("stdin", "").encode(),
                    mode=t.get("mode", "file"),
                    files=files,
                    source="ours",
                )
            )
    return cases


def all_cases() -> list[Case]:
    cases = upstream_cases() + our_cases()
    names = [c.name for c in cases]
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        raise ValueError(f"duplicate case names: {sorted(dup)}")
    return cases
