"""Write the phase 3 queue: a second screening pass and two set A passes.

    python3 jobs_phase3.py hunt bare codex-rubric > jobs-phase3.json

Main gets a second screening pass; its set A passes are the Dec 28 replay. Each
finalist gets a second screening pass and two set A passes. Jobs interleave
versions case by case, as in phase 2.
"""

import json
import sys
from pathlib import Path

E = Path(__file__).resolve().parent


def pinned(case):
    return f"{case['slug']}#{case['number']}@{case['head'][:12]}"


def main(finalists):
    screen = json.loads((E / "screen.cases.json").read_text())["cases"]
    set_a = json.loads((E / "set-a.cases.json").read_text())["cases"]
    jobs = []
    versions = ["main", *finalists]
    for i, case in enumerate(screen):
        order = versions[i % len(versions):] + versions[: i % len(versions)]
        for version in order:
            jobs.append({"version": version, "run": f"{version}-p2-s{i:03d}", "set": "screen", "case": pinned(case)})
    for number in (1, 2):
        for i, case in enumerate(set_a):
            order = finalists[i % len(finalists):] + finalists[: i % len(finalists)]
            for version in order:
                jobs.append({"version": version, "run": f"{version}-p{number}-a{i:03d}", "set": "set-a", "case": pinned(case)})
    print(json.dumps(jobs, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
