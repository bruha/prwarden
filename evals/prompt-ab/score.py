"""Score the prompt A/B from its replay logs.

    python3 score.py                      # every run in runs/, by version and set
    python3 score.py --labels             # also each label's hits, per version
    python3 score.py --unmatched FILE     # write confirmed findings no label explains

A run is runs/<version>-p<pass>-<group>.log. The Dec 28 replay of main's prompt on
set A is read from ../recall-ab/full-arm.log, whose generation and verification
prompts are byte-identical to main's. A label is found in a run when a confirmed
finding sits within two lines of it, as the harness matches, and raised when any
candidate does.
"""

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

E = Path(__file__).resolve().parent
TOLERANCE = 2
SETS = ("set-a", "set-b", "set-c", "set-d-prwarden", "set-d-private")
# Main's two Dec 28 passes over set A, copied beside the runs; the original path is
# the first machine's.
DEC28 = E / "dec28-main-set-a.log"
if not DEC28.exists():
    DEC28 = E.parent / "recall-ab" / "full-arm.log"


def load_sets():
    case_set, labels = {}, {}
    for name in SETS:
        cases = E / f"{name}.cases.json"
        if not cases.exists():
            continue
        for case in json.loads(cases.read_text())["cases"]:
            case_set[f"{case['slug']}#{case['number']}@{case['head'][:12]}"] = name
        labels.update(json.loads((E / f"{name}.labels.json").read_text())["labels"])
    return case_set, labels


def parse(path, default_pass=1):
    """Return {pass: {case: record}} from one replay log; a retried case keeps its last."""

    runs = defaultdict(dict)
    current, case = default_pass, None
    for line in path.read_text(encoding="utf-8").splitlines():
        found = re.match(r"\s+pass (\d+) of \d+:", line)
        if found:
            current = default_pass + int(found.group(1)) - 1
            continue
        found = re.match(r"\s+- (\S+#\d+@[0-9a-f]{12}) against", line)
        if found:
            case = found.group(1)
            runs[current][case] = {
                "status": "running", "confirmed": [], "rejected": [], "verdict": None,
                "credits": 0.0, "seconds": 0, "error": None, "retries": 0,
            }
            continue
        if case is None or not line.startswith("      ->"):
            continue
        record = runs[current][case]
        if (found := re.search(r"-> Confirmed finding \[(\w+)\] (\S+):(\d+) (.*)", line)):
            record["confirmed"].append((found.group(2), int(found.group(3)), found.group(1), found.group(4)))
        elif (found := re.search(r"-> Rejected candidate \[(\w+)\] (\S+):(\d+) (.*)", line)):
            record["rejected"].append((found.group(2), int(found.group(3)), found.group(1), found.group(4)))
        elif (found := re.search(r"-> Would (approve|withhold)", line)):
            record["verdict"] = found.group(1)
            record["status"] = "scored"
        elif (found := re.search(r"Spent (?:(\d+)m)?(\d+)s of model time and ([\d.]+) credits", line)):
            record["credits"] = float(found.group(3))
            record["seconds"] = int(found.group(1) or 0) * 60 + int(found.group(2))
        elif "-> ERROR:" in line:
            record["status"] = "failed"
            record["error"] = line.split("ERROR:", 1)[1].strip()[:160]
        elif "correction retry" in line.lower() or "Retrying" in line:
            record["retries"] += 1
        elif "-> Skipped:" in line:
            record["status"] = "skipped"
    return runs


def near(anchors, path, line):
    return any(p == path and abs(n - line) <= TOLERANCE for p, n, *_ in anchors)


def collect():
    """Return {version: {pass: {case: record}}} over every run."""

    versions = defaultdict(lambda: defaultdict(dict))
    for log in sorted((E / "runs").glob("*.log")):
        found = re.match(r"(.+)-p(\d+)-(\w+)$", log.stem)
        if not found:
            continue
        version, number = found.group(1), int(found.group(2))
        for pass_number, cases in parse(log, number).items():
            for case, record in cases.items():
                # A finished review stands; a failed attempt never replaces it.
                kept = versions[version][pass_number].get(case)
                if kept is None or (kept["status"] != "scored" and record["status"] == "scored"):
                    versions[version][pass_number][case] = record
                elif kept["status"] != "scored":
                    kept["credits"] += record["credits"]
    if DEC28.exists():
        # Only set A comes from Dec 28; every other set compares runs of the same day.
        set_a = load_sets()[0]
        for pass_number, cases in parse(DEC28, 1).items():
            for case, record in cases.items():
                if set_a.get(case) == "set-a":
                    record["dec28"] = True
                    versions["main"][pass_number].setdefault(case, record)
    return versions


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--labels", action="store_true")
    parser.add_argument("--unmatched", type=Path)
    args = parser.parse_args()
    case_set, labels = load_sets()
    versions = collect()
    acted = {
        case: [(i["path"], i["line"]) for i in entry.get("expected", []) if i.get("outcome") == "acted_on"]
        for case, entry in labels.items()
    }
    controls = {case for case, entry in labels.items() if entry.get("control")}
    rows, hits, unmatched = [], defaultdict(lambda: defaultdict(int)), []
    for version, passes in sorted(versions.items()):
        for pass_number, cases in sorted(passes.items()):
            tally = defaultdict(lambda: defaultdict(float))
            for case, record in cases.items():
                name = case_set.get(case)
                if name is None:
                    continue
                t = tally[name]
                t["cases"] += 1
                t["credits"] += record["credits"]
                t["minutes"] += record["seconds"] / 60
                if record["status"] != "scored":
                    t["failed"] += 1
                    continue
                for path, line in acted.get(case, []):
                    t["labels"] += 1
                    found = near(record["confirmed"], path, line)
                    raised = found or near(record["rejected"], path, line)
                    t["found"] += found
                    t["raised"] += raised
                    hits[(case, path, line)][version] += found
                for path, line, severity, title in record["confirmed"]:
                    if not any(abs(line - n) <= TOLERANCE and path == p for p, n in acted.get(case, [])):
                        t["unmatched"] += 1
                        unmatched.append({"version": version, "pass": pass_number, "set": name, "case": case,
                                          "anchor": f"{path}:{line}", "severity": severity, "title": title})
                t["confirmed"] += len(record["confirmed"])
                t["candidates"] += len(record["confirmed"]) + len(record["rejected"])
                if case in controls:
                    t["controls"] += 1
                    t["held"] += record["verdict"] == "withhold"
                elif acted.get(case):
                    t["defect_heads"] += 1
                    t["approved_defect_heads"] += record["verdict"] == "approve"
            for name, t in sorted(tally.items()):
                rows.append((version, pass_number, name, t))
    print(f"{'version':15} {'p':>1} {'set':15} {'cases':>5} {'found':>9} {'raised':>6} {'held':>7} {'appr-bad':>8} {'unmatch':>7} {'cands':>5} {'fail':>4} {'credits':>7} {'cr/case':>7}")
    for version, pass_number, name, t in rows:
        found = f"{int(t['found'])}/{int(t['labels'])}" if t["labels"] else "-"
        held = f"{int(t['held'])}/{int(t['controls'])}" if t["controls"] else "-"
        bad = f"{int(t['approved_defect_heads'])}/{int(t['defect_heads'])}" if t["defect_heads"] else "-"
        scored = t["cases"] - t["failed"]
        print(f"{version:15} {pass_number:>1} {name:15} {int(t['cases']):>5} {found:>9} {int(t['raised']):>6} {held:>7} {bad:>8} {int(t['unmatched']):>7} {int(t['candidates']):>5} {int(t['failed']):>4} {t['credits']:>7.0f} {t['credits'] / max(scored, 1):>7.1f}")
    today = sum(
        r["credits"] for log in (E / "runs").glob("*.log") for p in parse(log).values() for r in p.values()
    )
    print(f"\nCredits spent in runs/ (every attempt, the smoke included): {today:.0f}")
    if args.labels:
        names = sorted(versions)
        print("\nlabel" + "".join(f" {n[:9]:>9}" for n in names))
        for (case, path, line), by_version in sorted(hits.items()):
            print(f"{case_set.get(case, '?')[4:]:9} {case.split('/')[-1][:22]:22} {path.split('/')[-1]}:{line}"
                  + "".join(f" {by_version.get(n, 0):>9}" for n in names))
    if args.unmatched:
        args.unmatched.write_text(json.dumps(unmatched, indent=1) + "\n")
        print(f"\n{len(unmatched)} unmatched confirmed findings written to {args.unmatched}")


if __name__ == "__main__":
    main()
