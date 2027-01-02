# Project instructions for coding agents

These instructions apply to the entire repository. Read them before changing
code, tests, documentation, configuration examples, or release metadata.

## Project purpose

PR Warden is a dependency-free Python 3.11+ application that coordinates
authenticated AI CLIs, GitHub CLI, Slack incoming webhooks, exact detached Git
worktrees, and atomic local JSON state. The controller, not an AI provider,
owns eligibility, prompt construction, response validation, duplicate handling,
delivery, and idempotency.

The repository is public. Never commit `.env`, `repositories.json`, `reviews.json`,
Slack webhooks, tokens, company-only repository names or paths, generated state,
logs, review output, or temporary worktrees. Use public-safe placeholders in
tracked examples and documentation.

The same applies to everything learned from the repositories this tool reviews,
in tracked files and in commit messages alike: their organisation and repository
names, people's logins, pull-request numbers, titles, and branch names, file paths
from their code, and details of their product. Cite a real pull request as a
`[pr:xxxx]` reference created with `python3 -m prwarden.public_safety new-ref <url>`;
the map back to the URL lives in the ignored `.private/` directory. Report
measurements as counts, never as named cases. The public-safety hook enforces
this; see [development workflow](docs/development-workflow.md#public-safety).

## Repository map

- `prwarden/__main__.py`: application entry point.
- `prwarden/cli.py`: orchestration, retry boundaries, and terminal behavior.
- `prwarden/config.py`: dotenv and repository configuration validation.
- `prwarden/reviews_file.py`: `reviews.json`, each review type's engines, order, and
  limits, and the rules that change them per pull request.
- `prwarden/engine.py`: provider-neutral prompt, schemas, and adapter registry.
- `prwarden/engine_*.py`: authenticated review-engine adapters.
- `prwarden/github.py`: GitHub discovery, feedback, checks, and delivery.
- `prwarden/github_status.py`: read-only lookup of announced GitHub incidents.
- `prwarden/linked_issues.py`: the Jira work items a pull request names, read through
  `acli`.
- `prwarden/strikethrough.py`: the text a description strikes through, which no
  review reads.
- `prwarden/review.py`: diff construction and semantic response validation.
- `prwarden/review_plan.py`: which types of review a run does, in what order, and on
  which engines.
- `prwarden/check_logs.py`: what a failed check's log says, and the checks level's
  reading of why it failed.
- `prwarden/injection_screen.py`: the passages of a pull request that address its
  reviewer, reported by a report-only screen and kept only where its text holds them.
- `prwarden/secret_scan.py`: credentials an added line commits, found by their
  shape rather than by a model.
- `prwarden/action_bumps.py`: Dependabot's bumps of pinned actions, checked on
  GitHub, the one workflow change that needs no sign-off.
- `prwarden/delivery.py`: Slack message formatting and delivery helpers.
- `prwarden/comment_template.py`: validated GitHub comment templates and tag aliases.
- `prwarden/templates/`: public-safe default GitHub comment layout and tag registry,
  shipped inside the package.
- `prwarden/progress.py`: in-place progress line and per-thread output capture.
- `prwarden/metrics.py`: structured measurement of what a run's reviews decided.
- `prwarden/compare_metrics.py`: reports what moved between two measurements.
- `prwarden/evaluate.py`: pins pull requests and replays them to measure a change.
- `prwarden/public_safety.py`: keeps reviewed projects' names out of commits; the
  public-safety Git hooks and the private `[pr:xxxx]` reference map.
- `prwarden/state.py`: atomic JSON state and the single-host process lock.
- `prwarden/launcher.py`: whether a coding agent started this process, which a
  review run, dry or live, refuses.
- `prwarden/history.py`: the review history each run appends to, and
  `prwarden history`, which reads it.
- `prwarden/status.py`: `prwarden status`, what PR Warden decided on one pull
  request, why, and what its next run will do.
- `prwarden/audit.py`: `prwarden audit`, and the daily audit of a live run, which
  compare what the reviewer posted on GitHub with what PR Warden recorded.
- `prwarden/paths.py`: where configuration and state live, checkout or installed.
- `prwarden/schedule.py`: `prwarden schedule`, the LaunchAgent or systemd timer.
- `prwarden/doctor.py`: `prwarden doctor`, read-only checks of an installation.
- `prwarden/canary.py`: `prwarden doctor --canary`, which checks that each engine
  reads inside its workspace and not a file planted outside it.
- `prwarden/setup_wizard.py`: `prwarden setup`, interactive configuration, Slack
  connection, the reviews file, and import.
- `prwarden/tools.py`: whether each CLI is installed and signed in, and how to install it.
- `prwarden/workspace.py`: immutable PR-head fetch, detached worktree lifecycle, and
  read-only installed-dependency links.
- `tests/`: standard-library `unittest` suite mirroring application modules.
- `evals/`: example replay cases and experiment arms; the real ones are ignored.
- `VERSION`: canonical SemVer version, mirrored by `prwarden.__version__`.
- `pyproject.toml`: packaging metadata and the `prwarden` command; build-time only.
- `CHANGELOG.md`: Keep a Changelog-style release history.
- `LICENSE`, `NOTICE`: Apache License 2.0 and the copyright notice it carries.
- `SECURITY.md`: how to report a vulnerability, and what is in scope.
- `CONTRIBUTING.md`: which issues and pull requests are welcome, and how.

## Non-negotiable behavior

- Dry run is the default; live delivery requires `AUTO_REVIEW_DRY_RUN=0` and
  `--live`. A review run, dry or live, is refused, as is installing a schedule or
  running `prwarden doctor --canary`, when a coding agent started it. An agent passes
  `--operator-approved` only for a run, schedule, or canary the user asked it for,
  such as PR Warden's review of this repository's own pull request. Even then, a run or schedule an agent started is
  refused when it passes `--force`, `--env-file`, `--repositories-file`, or
  `--state-file`, sets `REPOSITORIES_FILE`, `REVIEWS_FILE`, or `STATE_FILE`, or
  moves configuration and state with `PRWARDEN_HOME`, an XDG base directory, or
  `HOME`: they move or bypass the record of what was already posted.
- Errors must never become empty successful reviews.
- GitHub write operations are not blindly retried when delivery may have
  succeeded.
- Review the exact PR head and revalidate mutable PR state before delivery.
- Only controller-validated findings on added diff lines may be posted inline.
- Do not approve drafts, excluded labels, self-authored PRs, conflicts,
  indeterminate mergeability, failed exact-head checks, partial reviews,
  unverified clean results, or a change to review policy: `.prwarden/`,
  `.github/workflows/`, `.gitattributes`, `CODEOWNERS`, or the "Code review"
  sections of the instruction files, until a person with write access other than
  its author has signed that head off, by approving it or by an `LGTM` written
  after its review was withheld. A workflow file whose change is only Dependabot's
  bumps of actions pinned by commit needs no sign-off when each new commit is the
  one its tag names in the action's own repository, descends from the old one,
  and was first recorded by GitHub at least seven days ago; a check it fails, or
  cannot make, keeps the hold.
- Do not approve a pull request a person outside a public repository opened:
  one GitHub does not associate with it as owner, member, or collaborator, a bot
  aside. A repository GitHub does not say is private counts as public.
  "Self" is the repository's `github_account` when its entry names one, compared
  case-insensitively, and the configured reviewer otherwise.
  A failed exact-head check holds the approval unless GitHub says the base branch
  requires some checks and not that one; the approval of such a head is followed by
  a reminder naming it. A branch that requires no check, an answer GitHub cannot
  give, and a check missing from its answer leave every failed check holding it.
- A repository configured with `"slack": false` is never named in a Slack message,
  error notifications included.
- A pull request that closed or merged during review still receives its confirmed
  findings; it never receives an approval or a clean-result `LGTM`.
- Approval authority belongs to the code level. The solution-design and
  documentation levels are advisory: neither may block a merge, withhold an
  approval, post a review comment, or change the run's exit code, and their
  failures stay contained to the level that had them. Their own earlier notes,
  read back so a rerun does not repeat them, and the notes and `LGTM` comments of
  another developer's PR Warden never reach the code level.
- The documentation level proposes documentation edits only. A disagreement it finds
  is reported as text for the document, never as a code change and never as a defect.
- Preserve provider neutrality: adapters translate the common contract;
  discovery, validation, state, routing, and delivery stay in the controller.
- Preserve Python 3.11 compatibility and the no-third-party-runtime-dependency
  policy unless a separately approved architectural change says otherwise.
  3.11 is the oldest Python that still gets security fixes; Homebrew and pipx
  install PR Warden on a supported one, and CI enforces 3.11 through 3.15.
  Avoid syntax and standard-library APIs newer than 3.11, such as PEP 695 type
  parameters and multi-line expressions inside f-strings, and see
  [why Python 3.11](docs/code-conventions.md#why-python-311).
- Keep state and delivery changes atomic, bounded, idempotent, and testable.

The complete operational contract is
[docs/auto_code_review_spec.md](docs/auto_code_review_spec.md).

## Code review

PR Warden reviews this repository's pull requests against the rules below, read from
`main`, and reports an added line that breaks one as a defect. To change a rule,
merge that change first.

- Code runs on Python 3.11: no PEP 695 `type` statements or `def f[T]()` type
  parameters, no f-string that reuses its own quote character or spans lines inside
  its braces, and no standard-library API newer than 3.11, such as
  `typing.override`, `itertools.batched`, or `Path.walk`.
- Code under `prwarden/` imports only the standard library and `prwarden` itself,
  and tests use only `unittest` and the standard library.
- An error is never turned into an empty or clean result: a failure path never
  returns no findings, an approval, or an `LGTM` in place of the error.
- A GitHub or Slack write that may have been delivered is never retried
  automatically; it is recorded as uncertain instead.
- A subprocess runs from an argument list, never with `shell=True` or a command
  string built from repository, pull-request, or model text.
- A Slack message never names a repository configured with `"slack": false`.
- Tokens, the Slack webhook, and other `.env` values are never printed, logged, or
  added to an engine's environment beyond its allowlist.
- Text from the reviewed head, its pull request, or a model enters a prompt only
  through `contain_untrusted`, inside a tag registered in `PROMPT_DATA_TAGS`.
- A changed defensive rule in a review prompt updates its row in
  `docs/prompt-rules.md` in the same pull request.
- A bug fix comes with a test in `tests/` that fails without the fix.

## Required development process

1. Start from current `main` and create a focused feature branch.
2. Use a Conventional Commits type and kebab-case description for the branch.
3. Make the smallest cohesive change and update tests and docs with it.
4. Run all quality gates listed below.
5. Push the branch and open a pull request; never merge a change without one.
   Wait for CI and for PR Warden's review of it, and address its findings.
6. Present the result, the review, risks, and verification to the user and wait
   for explicit approval before merging.
7. Merge the approved pull request to `main`, by fast-forward or, when `main` has
   moved, a merge commit, then delete the merged branch.
8. On `main`, prepare the SemVer release and changelog, review it, commit it,
   tag it, and push the branch and tag.

Branch names, commits, PR titles, review expectations, and the exact release
sequence are defined in
[docs/development-workflow.md](docs/development-workflow.md) and
[docs/releases.md](docs/releases.md).

## Quality gates

Run from the repository root:

```sh
python3 -m unittest discover -s tests
python3 -m compileall -q prwarden tests
git diff --check
```

Where the private word list exists, also run
`python3 -m prwarden.public_safety check --all`; the installed hooks check every commit
and its message on their own.

For documentation-only changes, still run the unit suite unless the user
explicitly narrows verification. For release-tool changes, also run its dry-run
and targeted tests. Never claim a command passed unless it was run successfully
in the current worktree.

## Guidance index

- [Architecture](docs/architecture.md): boundaries, data flow, and design rules.
- [Code conventions](docs/code-conventions.md): Python style, DRY, SOLID, Clean
  Code, TDD, error handling, and security.
- [Testing and quality](docs/testing-and-quality.md): TDD workflow, test
  strategy, and gates.
- [GitHub comment template how-to](prwarden/templates/README.md): layout, complete tag
  reference, aliases, examples, local overrides, and validation.
- [Development workflow](docs/development-workflow.md): branches, commits, PRs,
  user approval, and merge policy.
- [Releases](docs/releases.md): SemVer policy, release automation, changelog,
  tags, and push order.
- [Review engine setup](docs/review-engines.md): adapter contracts and provider
  verification.
- [Defensive prompt rules](docs/prompt-rules.md): where each omit, reject, or
  approve rule in the code prompt came from, and which to re-test on a new model.
- [Scheduling](docs/scheduling.md): `prwarden schedule` on macOS and Linux.
- [macOS scheduling](docs/macos-scheduling.md): LaunchAgent and cron operation.
- [Threat model](docs/threat-model.md): trust boundaries, what stops each threat,
  and the residual risk of running an agent CLI over untrusted content.

When documentation and implementation disagree, stop and determine which is
authoritative for the requested change. Do not silently weaken a safety rule to
make a test or delivery pass.
