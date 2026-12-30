"""Assemble the confirmed findings no label explains, blind to version, for judging.

    python3 judge_input.py <version> [<version>...]   # writes judge/input.json

Each finding carries the case it was raised on and its full text from the run's
candidates file. A finding two versions raised at the same anchor of the same case
is judged once. The order is shuffled with a fixed seed, and the version map is
kept apart in judge/key.json, which the judge never reads.
"""

import json
import random
import re
import sys
from pathlib import Path

import score

E = Path(__file__).resolve().parent


def candidates_for(run: str, case: str):
    path = E / "runs" / f"{run}-candidates.json"
    if not path.exists():
        return []
    entry = json.loads(path.read_text())["candidates"].get(case) or {}
    return entry.get("candidates", [])


def main(versions):
    case_set, labels = score.load_sets()
    cases = {}
    for name in score.SETS:
        file = E / f"{name}.cases.json"
        if file.exists():
            for case in json.loads(file.read_text())["cases"]:
                cases[f"{case['slug']}#{case['number']}@{case['head'][:12]}"] = case
    repositories = {r["slug"]: r["path"] for r in json.loads((E / "repositories.json").read_text())}
    acted = {
        case: [(i["path"], i["line"]) for i in entry.get("expected", []) if i.get("outcome") == "acted_on"]
        for case, entry in labels.items()
    }
    findings, key = {}, {}
    for log in sorted((E / "runs").glob("*.log")):
        found = re.match(r"(.+)-p(\d+)-(\w+)$", log.stem)
        if not found or found.group(1) not in versions:
            continue
        for _, records in score.parse(log, int(found.group(2))).items():
            for case, record in records.items():
                if case not in case_set or record["status"] != "scored":
                    continue
                for path, line, severity, title in record["confirmed"]:
                    if score.near([(p, n) for p, n in acted.get(case, [])], path, line):
                        continue
                    anchor = (case, path, line)
                    same = next((a for a in findings if a[0] == case and a[1] == path and abs(a[2] - line) <= score.TOLERANCE), None)
                    if same is not None:
                        key[findings[same]["id"]].append(f"{found.group(1)} p{found.group(2)}")
                        continue
                    text = next((c for c in candidates_for(log.stem, case) if c.get("path") == path and c.get("line") == line), None)
                    c = cases[case]
                    finding_id = f"F{len(findings) + 1:03d}"
                    findings[anchor] = {
                        "id": finding_id, "repository": c["slug"], "checkout": repositories.get(c["slug"]),
                        "pull_request": c["number"], "head": c["head"], "base": c["base"],
                        "pr_title": c.get("title", ""), "kind": "control head" if labels.get(case, {}).get("control") else "head",
                        "severity": severity, "title": title, "path": path, "line": line,
                        "problem": (text or {}).get("problem", ""), "trigger": (text or {}).get("trigger", ""),
                        "impact": (text or {}).get("impact", ""), "suggestion": (text or {}).get("suggestion", ""),
                        "evidence": [f"{e.get('path')}:{e.get('line')} {e.get('excerpt')}" for e in (text or {}).get("evidence", [])],
                    }
                    key[finding_id] = [f"{found.group(1)} p{found.group(2)}"]
    items = list(findings.values())
    random.Random(20261230).shuffle(items)
    (E / "judge").mkdir(exist_ok=True)
    (E / "judge" / "input.json").write_text(json.dumps(items, indent=1) + "\n")
    (E / "judge" / "key.json").write_text(json.dumps(key, indent=1) + "\n")
    missing = sum(1 for i in items if not i["problem"])
    print(f"{len(items)} findings to judge, {missing} without text from a candidates file")


if __name__ == "__main__":
    main(set(sys.argv[1:]))
