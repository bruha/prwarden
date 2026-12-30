"""Run (version, case) replays through one queue, a few at a time, interleaved.

    nohup python3 scheduler.py jobs.json --workers 6 > runs/scheduler.log 2>&1 &

jobs.json lists {"version", "run", "set", "case"}. Jobs start in the listed order,
which interleaves versions, so no version reviews at a busier hour than another.
Each job is one harness replay of one pinned case. A job that Kiro refused for its
rate limit is queued again after a pause; any other failure is the harness's own
result, after its own retry, and stands. Finished runs are skipped on a restart.
"""

import argparse
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

E = Path(__file__).resolve().parent
RATE_LIMIT = re.compile(r"faster than your rate limit|rate limit|Too many requests|ThrottlingException", re.I)
DONE = re.compile(r"-> Would (approve|withhold)|Skipped: the pinned range changes nothing")
# A job a replaced scheduler left running is still writing its log.
IN_PROGRESS_SECONDS = 20 * 60


def running_replays() -> int:
    out = subprocess.run(["pgrep", "-f", "prwarden.evaluate"], capture_output=True, text=True).stdout
    return len(out.split())


def in_progress(run: str) -> bool:
    log = E / "runs" / f"{run}.log"
    return log.exists() and not finished(run) and time.time() - log.stat().st_mtime < IN_PROGRESS_SECONDS


def finished(run: str) -> bool:
    log = E / "runs" / f"{run}.log"
    return log.exists() and bool(DONE.search(log.read_text(encoding="utf-8", errors="replace")))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("jobs", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--max-attempts", type=int, default=6)
    args = parser.parse_args()
    jobs = json.loads(args.jobs.read_text())
    queue = [dict(job, attempt=1) for job in jobs]
    guard = threading.Lock()
    pause_until = [0.0]
    counts = {"done": 0, "failed": 0, "requeued": 0}

    def worker():
        while True:
            with guard:
                if not queue:
                    return
                job = queue.pop(0)
            run = job["run"] if job["attempt"] == 1 else f"{job['run']}_r{job['attempt']}"
            if finished(job["run"]) or any(finished(f"{job['run']}_r{k}") for k in range(2, args.max_attempts + 1)):
                continue
            if job["attempt"] == 1 and in_progress(job["run"]):
                print(f"{time.strftime('%H:%M:%S')} left   {job['run']}: a replaced scheduler is running it", flush=True)
                continue
            # Every replay on this machine counts, the ones a replaced scheduler left included.
            while time.time() < pause_until[0] or running_replays() >= args.workers:
                time.sleep(5)
            started = time.time()
            subprocess.run(
                [str(E / "replay.sh"), job["version"], run, job["set"], "--case", job["case"]],
                check=False,
            )
            log = (E / "runs" / f"{run}.log").read_text(encoding="utf-8", errors="replace")
            took = int(time.time() - started)
            if DONE.search(log):
                with guard:
                    counts["done"] += 1
                print(f"{time.strftime('%H:%M:%S')} done   {run} in {took}s", flush=True)
            elif RATE_LIMIT.search(log) and job["attempt"] < args.max_attempts:
                with guard:
                    counts["requeued"] += 1
                    pause_until[0] = max(pause_until[0], time.time() + 60 * job["attempt"])
                    queue.append(dict(job, attempt=job["attempt"] + 1))
                print(f"{time.strftime('%H:%M:%S')} limit  {run}; queued again, pausing starts", flush=True)
            else:
                with guard:
                    counts["failed"] += 1
                print(f"{time.strftime('%H:%M:%S')} failed {run} in {took}s", flush=True)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(args.workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    print(f"{time.strftime('%H:%M:%S')} all jobs ended: {counts}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
