"""Apply PREREGISTRATION.md's adoption bar to every finalist, against main.

    python3 decide.py codex-rubric bare assume-defect bare-diligence

Pass 1 is screening, pass 2 is phase 3. Hidden labels are sets B and C. The judge's
verdicts come from judge/verdicts.json, mapped to versions through judge/key.json.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

import score

E = Path(__file__).resolve().parent
HIDDEN = ("set-b", "set-c")
CONTROLS = ("set-d-prwarden", "set-d-private")


def summarise(version, passes, case_set, acted, controls):
    hits, held, credits, scored, failed = defaultdict(int), 0, 0.0, 0, 0
    for number in (1, 2):
        for case, record in passes.get(number, {}).items():
            name = case_set.get(case)
            if name not in HIDDEN + CONTROLS:
                continue
            credits += record["credits"]
            if record["status"] != "scored":
                failed += 1
                continue
            scored += 1
            if name in HIDDEN:
                for path, line in acted.get(case, []):
                    hits[(case, path, line)] += score.near(record["confirmed"], path, line)
            elif case in controls:
                held += record["verdict"] == "withhold"
    return {"hits": hits, "found": sum(hits.values()), "held": held, "credits": credits,
            "per_case": credits / max(scored, 1), "failed": failed, "scored": scored}


def judged(version):
    verdicts_file, key_file = E / "judge" / "verdicts.json", E / "judge" / "key.json"
    if not verdicts_file.exists():
        return None
    verdicts = {v["id"]: v["verdict"] for v in json.loads(verdicts_file.read_text())}
    key = json.loads(key_file.read_text())
    mine = [verdicts[i] for i, runs in key.items() if i in verdicts and any(r.split()[0] == version for r in runs)]
    return {"total": len(mine), "real": mine.count("real"), "by_verdict": {v: mine.count(v) for v in sorted(set(mine))}}


def main(finalists):
    case_set, labels = score.load_sets()
    versions = score.collect()
    acted = {c: [(i["path"], i["line"]) for i in e.get("expected", []) if i.get("outcome") == "acted_on"] for c, e in labels.items()}
    controls = {c for c, e in labels.items() if e.get("control")}
    base = summarise("main", versions["main"], case_set, acted, controls)
    for number in (1, 2):
        missing = [n for n in HIDDEN + CONTROLS if not any(case_set.get(c) == n for c in versions["main"].get(number, {}))]
        if missing:
            print(f"main has no pass {number} for {missing}; the bar needs both passes")
    print(f"main: hidden {base['found']}/74 runs, held {base['held']}/40, {base['per_case']:.1f} credits per case, {base['failed']} failed")
    for version in finalists:
        s = summarise(version, versions[version], case_set, acted, controls)
        better = sum(1 for k in s["hits"] if s["hits"][k] > base["hits"].get(k, 0))
        worse = sum(1 for k in s["hits"] if s["hits"][k] < base["hits"].get(k, 0))
        j = judged(version)
        checks = {
            "1 recall": s["found"] - base["found"] >= 6 and better > worse,
            "2 controls": s["held"] <= base["held"] + 1,
            "3 judged real": j is not None and j["total"] > 0 and j["real"] / j["total"] >= 2 / 3,
            "4 cost": s["per_case"] <= 1.3 * base["per_case"],
        }
        print(f"\n{version}: hidden {s['found']}/74 runs ({s['found'] - base['found']:+d} vs main; labels it finds more often {better}, less often {worse})")
        print(f"  held {s['held']}/40 controls (main {base['held']}), {s['per_case']:.1f} credits per case ({s['per_case'] / base['per_case']:.2f}x main), {s['failed']} failed")
        print(f"  judged: {j if j else 'no verdicts yet'}")
        for name, ok in checks.items():
            print(f"  {'PASS' if ok else 'FAIL'} {name}")
        print(f"  => {'meets the bar: adopt' if all(checks.values()) else ('reported, not adopted' if checks['1 recall'] and checks['2 controls'] else 'not adopted')}")
    j = judged("main")
    print(f"\nmain judged: {j if j else 'no verdicts yet'}")


if __name__ == "__main__":
    main(sys.argv[1:])
