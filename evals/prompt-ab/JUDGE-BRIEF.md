# Brief for the judge (phase 4)

Send this as one `delegate_task` to Kiro with `gpt-5.6-sol` at high reasoning
effort, after `python3 judge_input.py main codex-rubric bare assume-defect
bare-diligence` has written `judge/input.json`. The judge never sees `judge/key.json`.

---

You are judging confirmed findings of an automated code reviewer, for an
experiment. You do not know which reviewer configuration raised which finding, and
you must not try to find out: do not open evals/results/prompt-ab/judge/key.json or
any file under evals/results/prompt-ab/runs.

Input: evals/results/prompt-ab/judge/input.json (relative to the repository root
you are in). Each item has an id, the repository, a local checkout path, the pull
request number and title, its head and base commits, and the finding: severity,
title, path, line, problem, trigger, impact, suggestion, and evidence citations.
"kind" says whether the head is an ordinary pull request or one that was approved
and merged unchanged.

For each item:
1. Read the change with `git -C <checkout> diff <base> <head>` and the cited code
   with `git -C <checkout> show <head>:<path>`. Read callers and definitions the
   claim depends on. For a Python repository you may create a temporary detached
   worktree (`git -C <checkout> worktree add --detach /tmp/judge-<id> <head>`) and
   run a short script against it to check the claim; remove the worktree after.
2. Decide one verdict:
   - `real`: the code does what the finding says, the impact follows, and this
     change introduced or exposed it; a maintainer would fix it before merging.
   - `minor`: true, but too small for a maintainer to want it fixed in this change.
   - `pre_existing`: true, but present before this change and not made worse by it.
   - `not_a_defect`: the claim is wrong about what the code does, or the behaviour
     is intended and documented.
   - `unclear`: the code you can read cannot settle it.
3. Give one or two sentences of reason, citing the file and line that settled it.

Rules: never edit any file in a checkout, never push, post, comment, or open
anything, and never run a project's commands that reach the network. The only file
you write is evals/results/prompt-ab/judge/verdicts.json: a JSON list of
{"id", "verdict", "reason"}, one per input item.

Final reply: only the count of each verdict and how many items you judged.
