"""Rebuild screen.cases.json and screen.labels.json from the four screening sets.

    python3 build_screen.py

Screening replays sets B, C, and both halves of D in this order; the order fixes
which scheduler job number each case gets, so it must not change.
"""

import json
from pathlib import Path

E = Path(__file__).resolve().parent
ORDER = ("set-b", "set-c", "set-d-prwarden", "set-d-private")

cases, labels = [], {}
for name in ORDER:
    cases += json.loads((E / f"{name}.cases.json").read_text())["cases"]
    labels.update(json.loads((E / f"{name}.labels.json").read_text())["labels"])
(E / "screen.cases.json").write_text(json.dumps({"captured": "screen", "cases": cases}, indent=1) + "\n")
(E / "screen.labels.json").write_text(json.dumps({"labels": labels}, indent=1) + "\n")
acted = sum(1 for e in labels.values() for i in e.get("expected", []) if i.get("outcome") == "acted_on")
print(f"  screen: {len(cases)} cases, {acted} labels, {sum(1 for e in labels.values() if e.get('control'))} controls")
