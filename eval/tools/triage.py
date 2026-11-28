"""Group failing golden cases by their first difference (a debugging aid).

    python eval/tools/triage.py <check.json> [N]
"""
import collections
import json
import re
import sys

d = json.load(open(sys.argv[1]))
n = int(sys.argv[2]) if len(sys.argv) > 2 else 12
groups = collections.defaultdict(list)
for c in d["cases"]:
    if c["passed"]:
        continue
    t = "\n".join(c["diffs"])
    m = re.search(r"panicked at (src/\S+?):", t)
    if m:
        key = "PANIC " + m.group(1) + " " + (re.search(r"\n\+([^\n]*)\n", t[t.index("panicked"):]) or [None, ""])[1][:60]
    else:
        first = c["diffs"][0]
        if first.startswith(("stdout", "stderr")) or " differs" in first:
            lines = [l for l in first.splitlines() if l[:1] in "+-" and not l.startswith(("---", "+++"))]
            key = first.split(":")[0] + " | " + " / ".join(l[:50] for l in lines[:2])
        else:
            key = first[:90]
    groups[key].append(c["name"])
print(f"{d['passed']}/{d['total']} pass, {sum(map(len, groups.values()))} fail in {len(groups)} groups")
for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:n]:
    print(f"{len(v):4d}  {k}\n      e.g. {', '.join(v[:4])}")
