"""pytest view of the golden-file check.

    ED_BIN=path/to/ed pytest tests/            # default ED_BIN is build/c-plain/ed
"""

import os

import pytest

from harness.__main__ import load_golden
from harness.core import ROOT, compare, run

ED_BIN = os.environ.get("ED_BIN", str(ROOT / "build" / "c-plain" / "ed"))
PAIRS = load_golden()


@pytest.mark.parametrize("case,expected", PAIRS, ids=[c.name for c, _ in PAIRS])
def test_matches_golden(case, expected):
    diffs = compare(expected, run(ED_BIN, case))
    assert not diffs, "\n".join(diffs)
