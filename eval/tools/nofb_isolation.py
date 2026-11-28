"""Per-module build status of the no-feedback baseline.

In no-feedback mode the pipeline keeps each failing module in the crate (so
the final crate is the raw one-shot output), which makes every later module's
build fail too. This script rebuilds each module's single attempt on its own,
with all other modules as contract stubs, and counts its compiler errors.

    python eval/tools/nofb_isolation.py [run]     # default run: nofb
Writes eval/nofb-isolation.json.
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from llm.translate import ORDER, cargo_build, n_errors, setup_crate  # noqa: E402

run = sys.argv[1] if len(sys.argv) > 1 else "nofb"
res = {}
for cfile, module in ORDER:
    d = ROOT / "llm" / "runs" / run / "p1" / module / "attempt-1"
    src = d / f"{module}.fixed.rs"
    if not src.exists():
        src = d / f"{module}.rs"
    if not src.exists():
        res[module] = {"code": False}
        continue
    tmp = Path(tempfile.mkdtemp(prefix="nofb-"))
    crate = tmp / "crate"
    setup_crate(crate)
    shutil.copy(src, crate / "src" / f"{module}.rs")
    ok, out = cargo_build(crate)
    res[module] = {"code": True, "builds_alone": ok, "errors": 0 if ok else n_errors(out),
                   "from": str(src.relative_to(ROOT))}
    shutil.rmtree(tmp, ignore_errors=True)
    print(module, res[module], flush=True)
(ROOT / "eval" / "nofb-isolation.json").write_text(json.dumps(res, indent=1))
print(f"{sum(1 for r in res.values() if r.get('builds_alone'))}/{len(res)} modules build on their own")
