# Prompt A/B: how to continue on another machine

Checkpoint of 2026-12-30, taken after screening (phase 2). This directory holds the
public half: the tools, the public sets, the decision rules, and Git bundles of the
exact commits. The private half, the private sets and every log so far, travels as
`prompt-ab-private-checkpoint.tar.gz` and never enters Git.

## What this is

Seven versions of the code review's generation prompt, from a 658-word bare minimum
to main's 2,287 words and three additions to main, replayed with the same engines on
the same cases. Only the generation pass differs; every version's verification
prompt is main's, byte for byte. Read PREREGISTRATION.md first, then DEVIATIONS.md
and RESULTS-PHASE2.md.

| Phase | Status |
|---|---|
| 0 build sets and versions | done |
| 1 smoke | done |
| 2 screening, 7 versions x 56 cases | done, 4,243 credits |
| 3 second screening pass for main and 4 finalists, 2 set A passes per finalist | to do, about 4,500 credits |
| 4 blind judging of unexplained confirmed findings | to do, a few hundred credits |
| 5 decision, write-up, and a PR if a version passes | to do |

## What the machine needs

- A prwarden checkout of this branch, with Python 3.11 or newer and Git.
- `kiro-cli` signed in, offering `claude-opus-5.5` and `gpt-5.6-luna`.
- `gh` signed in with read access to bruha/prwarden and to the private
  repositories the archive names, and `acli` signed in to the same Jira site.
- A checkout of each private repository. Setup finds it in
  `~/.config/prwarden/repositories.json` or at the path the archive records. A
  replay reads a checkout's own files only for installed dependencies, so setup
  checks that each one has dependencies installed exactly where screening had them,
  and that those two are at the commit and lockfile screening used. It prints the
  fix for any mismatch.
- The archive, copied from the first machine.

## Step 1: set up

From the repository root:

```sh
git switch test/prompt-ab-checkpoint
sh evals/prompt-ab/setup.sh /path/to/prompt-ab-private-checkpoint.tar.gz
```

It builds `evals/results/prompt-ab/` (ignored by Git): a local mirror with the
planted commits, a clone of it, one worktree per version at the recorded commit, the
screening set, and this machine's repository paths. It then checks that every
verification prompt is main's and every case builds its diff. Run everything below
from `evals/results/prompt-ab/`.

## Step 2: phase 3

```sh
python3 jobs_phase3.py codex-rubric bare assume-defect bare-diligence > jobs-phase3.json
nohup python3 scheduler.py jobs-phase3.json --workers 8 > runs/scheduler-phase3.log 2>&1 &
```

368 jobs: a second screening pass for main and the four finalists (5 x 56), and
two set A passes for each finalist (4 x 11 x 2). At 8 to 10 sessions it takes about
3.5 hours. The first account refused calls at 14 sessions and none at 10.

- Watch `runs/scheduler-phase3.log`: a `limit` line means Kiro refused a call; the
  job is queued again after a pause. Many of them mean too many workers: stop the
  scheduler with `kill`, and start it again with fewer. A restart skips finished
  jobs and leaves running ones alone.
- `python3 score.py` prints the running table and the credits spent so far,
  screening included. Stop starting jobs once the total passes 9,700.
- A `failed` line is the harness's own result after its own retry, and stands.

## Step 3: phase 4, the judge

```sh
python3 judge_input.py main codex-rubric bare assume-defect bare-diligence
```

Then send JUDGE-BRIEF.md's brief, unchanged, to one Kiro child running
`gpt-5.6-sol` at high effort. It writes `judge/verdicts.json`.

## Step 4: decide and report

```sh
python3 score.py --labels
python3 decide.py codex-rubric bare assume-defect bare-diligence
```

`decide.py` applies the four checks of the adoption bar to each finalist against
main over both passes. Write RESULTS.md beside this file with the tables, each
version's verdict, the judge's counts, what set A says, and the credits spent. Name
no private repository, person, path, or Jira key in it or anywhere in Git; report
private sets as counts. Then read `planted/answer-key.json` from the archive and
say which planted defects each finalist found.

## Step 5: only if a version meets the bar

Port its generation-prompt text into `prwarden/engine.py` as a normal pull request
from `main`, following AGENTS.md: replace main's generation wording, keep the
verification wording, update `docs/prompt-rules.md` row by row, add tests in
`tests/test_engine.py` that pin which pass reads which rule, and put the
measurement in the PR description. A version adapted from Codex's review prompt
also adds the Apache-2.0 attribution to NOTICE. Run PR Warden and Codex on it as
usual.

## Rules for every step

- Replays are dry runs: `eval.env` keeps `AUTO_REVIEW_DRY_RUN=1` and uses its own
  state file, so nothing is posted and production state is never read or written.
- Never commit anything under `evals/results/`, the archive, or a private name.
- Never push the planted commits or the version commits anywhere; they live in the
  bundles and the local mirror.
- Do not change a version's commit. A harness bug is fixed as in DEVIATIONS.md 3:
  prove the prompts unchanged, re-run only what it broke, and record it.

## Files

| File | What |
|---|---|
| PREREGISTRATION.md, DEVIATIONS.md, RESULTS-PHASE2.md | the rules, what changed, screening |
| versions.json, variants.bundle | each version's commit, and those commits |
| variants.py | how each version was made from main |
| planted.bundle, planted/manifest.json, planted/candidates.json | set C's commits, anchors, and source PRs |
| set-a, set-c, set-d-prwarden `.cases.json`/`.labels.json` | the public sets, with each PR's author left out; the archive's exact copies, which setup uses, keep it |
| arms.json, reviews-code.json, eval.env.example | engines and run settings |
| setup.sh, build_screen.py, check_prompts.py | setup and its checks |
| replay.sh, scheduler.py, jobs_phase3.py | running replays |
| score.py, decide.py, judge_input.py, JUDGE-BRIEF.md | scoring, deciding, judging |
