#!/bin/sh
# Rebuild the prompt A/B's working directory on another machine.
#
#   sh evals/prompt-ab/setup.sh /path/to/prompt-ab-private.tar.gz
#
# Run from the root of a prwarden checkout of the checkpoint branch. It creates
# evals/results/prompt-ab (ignored by Git) with the tools, the public and private
# sets, the earlier runs, a local mirror holding the planted commits, a clone of
# it, and one worktree per prompt version at the exact commit screening used.
# It stops on anything that would make this machine's replays differ from the
# first machine's, and says how to fix it.
set -eu
ARCHIVE=${1:?usage: setup.sh /path/to/prompt-ab-private.tar.gz}
ROOT=$(git rev-parse --show-toplevel)
SRC=$ROOT/evals/prompt-ab
E=$ROOT/evals/results/prompt-ab
git -C "$ROOT" check-ignore -q "$E" || { echo "evals/results is not ignored here; stopping"; exit 1; }
mkdir -p "$E/runs" "$E/trees"
cp -R "$SRC"/. "$E"/
tar -xzf "$ARCHIVE" -C "$E"
chmod 600 "$E/repositories.json"
[ -f "$E/eval.env" ] || cp "$E/eval.env.example" "$E/eval.env"
chmod 600 "$E/eval.env"

echo "== mirror with the planted commits"
# The harness checks that a checkout's origin ends in the repository slug.
M=$E/mirror/bruha/prwarden.git
mkdir -p "$(dirname "$M")"
[ -d "$M" ] || git clone --quiet --mirror https://github.com/bruha/prwarden.git "$M"
git -C "$M" config uploadpack.allowAnySHA1InWant true
git -C "$M" config remote.origin.mirror false
git -C "$M" remote set-url --push origin /dev/null/no-push
git bundle verify -q "$E/planted.bundle"
git -C "$M" fetch --quiet "$E/planted.bundle" 'refs/heads/planted/*:refs/heads/planted/*'
[ -d "$E/clone" ] || git clone --quiet "$M" "$E/clone"
git -C "$E/clone" fetch --quiet origin 'refs/heads/planted/*:refs/remotes/origin/planted/*'

echo "== one worktree per version"
git bundle verify -q "$E/variants.bundle"
git -C "$ROOT" fetch --quiet origin main
git -C "$ROOT" fetch --quiet "$E/variants.bundle" 'refs/heads/exp/*:refs/heads/exp/*'
python3 - "$E" "$ROOT" <<'EOF'
import json, subprocess, sys
from pathlib import Path
E, ROOT = Path(sys.argv[1]), sys.argv[2]
versions = json.loads((E / "versions.json").read_text())
for name, commit in versions.items():
    tree = E / "trees" / name
    if not tree.exists():
        subprocess.run(["git", "-C", ROOT, "worktree", "add", "--quiet", "--detach", str(tree), commit], check=True)
    head = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    if not head.startswith(commit):
        sys.exit(f"{name} is at {head[:12]}, not {commit}; remove {tree} and run setup again")
    print(f"  {name:15} {commit}")
EOF

echo "== repositories: this machine's paths"
python3 - "$E" <<'EOF'
import hashlib, json, subprocess, sys
from pathlib import Path
E = Path(sys.argv[1])
entries = json.loads((E / "repositories.json").read_text())
state = {s["slug"]: s for s in json.loads((E / "private-checkout-state.json").read_text())}
local = {}
config = Path.home() / ".config" / "prwarden" / "repositories.json"
if config.exists():
    local = {r["slug"]: r for r in json.loads(config.read_text()) if r.get("path")}
problems = []
for entry in entries:
    if entry["slug"] == "bruha/prwarden":
        entry["path"] = str(E / "clone")
        continue
    path = Path(entry["path"]).expanduser()
    if not path.is_dir() and entry["slug"] in local:
        path = Path(local[entry["slug"]]["path"]).expanduser()
    entry["path"] = str(path)
    want = state[entry["slug"]]
    if not (path / ".git").exists():
        problems.append(f"{entry['slug']}: no checkout at {path}. Clone it there, or set its path in "
                        f"{config}.")
        continue
    # A replay reads a checkout's own files only for installed dependencies: their
    # directories, and the lockfile that says which versions they hold. Everything
    # else comes from the pinned commits.
    if want["installed"]:
        head = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        if head != want["head"]:
            problems.append(f"{entry['slug']}: checkout at {head[:12]}, screening used {want['head'][:12]}: "
                            f"`git -C {path} fetch && git -C {path} checkout {want['head']}`, then reinstall its dependencies")
        for name, digest in want["lockfiles"].items():
            file = path / name
            if not file.exists() or hashlib.sha256(file.read_bytes()).hexdigest()[:16] != digest:
                problems.append(f"{entry['slug']}: {name} differs from screening's; check out {want['head'][:12]} with no local edits")
    for directory in ("node_modules", ".venv", "vendor"):
        had, has = directory in want["installed"], (path / directory).is_dir()
        if had and not has:
            problems.append(f"{entry['slug']}: screening linked {directory}; install it from the lockfile at {want['head'][:12]}")
        if has and not had:
            problems.append(f"{entry['slug']}: has {directory}, which screening did not; move it aside while the A/B runs")
(E / "repositories.json").write_text(json.dumps(entries, indent=2) + "\n")
for problem in problems:
    print("  FIX:", problem)
if problems:
    sys.exit("Fix the items above and run setup again: replays here must read what screening read.")
print("  every checkout matches screening's")
EOF

echo "== sets, prompts, and the harness"
python3 "$E/build_screen.py"
cd "$E/trees/main" && python3 - "$E" <<'EOF'
import json, sys
from pathlib import Path
E = Path(sys.argv[1])
from prwarden.linked_issues import find_jira_keys, read_work_item
# Screening read the Jira work items private cases name, through acli. Read one per
# project here, so a replay on this machine reads the same context.
entries = {r["slug"]: r for r in json.loads((E / "repositories.json").read_text())}
seen, failures = set(), []
for name in ("set-b", "set-d-private"):
    for case in json.loads((E / f"{name}.cases.json").read_text())["cases"]:
        projects = entries[case["slug"]].get("jira_projects") or []
        for key in find_jira_keys([case.get("title", ""), case.get("head_ref", ""), case.get("body", "")], projects, 1):
            project = key.split("-")[0]
            if project in seen:
                continue
            seen.add(project)
            try:
                read_work_item(key)
            except Exception as error:
                failures.append(f"{project}: {error}")
for failure in failures:
    print("  FIX: Jira work items of", failure)
if failures:
    sys.exit("Sign acli in to the same Jira site (`acli jira auth login`) and run setup again.")
print(f"  acli reads the work items of {len(seen)} Jira project(s)")
EOF
cd "$ROOT"
for name in $(python3 -c "import json;print(' '.join(json.load(open('$E/versions.json'))))"); do
  python3 "$E/check_prompts.py" "$E/trees/$name" > "$E/runs/.prompts-$name.json"
done
python3 - "$E" <<'EOF'
import json, sys
from pathlib import Path
E = Path(sys.argv[1])
main = json.loads((E / "runs/.prompts-main.json").read_text())
for file in sorted((E / "runs").glob(".prompts-*.json")):
    v = json.loads(file.read_text())
    if any(v[m]["ver"] != main[m]["ver"] for m in main):
        sys.exit(f"{file.name}: the verification prompt differs from main's; stopping")
print("  every version's verification prompt is main's, byte for byte")
EOF
cd "$E/trees/main" && python3 - "$E" <<'EOF'
import sys
from pathlib import Path
E = Path(sys.argv[1])
from prwarden.config import load_settings
from prwarden.evaluate import changed_files, load_arm, load_cases
s = load_arm(E / "arms.json", "opus-code").applied_to(load_settings(E / "eval.env", E / "repositories.json"))
assert s.dry_run, "eval.env must keep AUTO_REVIEW_DRY_RUN=1"
repos = {r.slug: r for r in s.repositories}
for name in ("screen", "set-a"):
    cases = load_cases(E / f"{name}.cases.json")
    empty = [c.pinned for c in cases if not changed_files(repos[c.slug].path, c.base, c.head)]
    if empty:
        sys.exit(f"{name}: no diff for {empty}; a pinned commit is missing from its checkout")
    print(f"  {name}: {len(cases)} cases build their diffs")
print("Setup done. Continue with CONTINUE.md, step 2.")
EOF
