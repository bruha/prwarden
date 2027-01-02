# Architecture recommendations

## Boundaries

Keep the controller provider-neutral. `ReviewEngine` adapters translate a
shared prompt and structured-output contract to authenticated provider CLIs.
They must not own GitHub discovery, eligibility, finding validation, state,
routing, or delivery policy.

The shared prompt states only what holds for every engine. A limit, sandbox rule,
or failure consequence that is true of one CLI belongs in that adapter's own prompt
section, because the same shared prompt is what every engine reads, the fallback
included: text that describes one provider's behavior misinforms the others. The
candidate pass and the verification pass read one template, and `build_prompt`
words the rules that decide a tie apart for each: the candidate pass reads what a
missed defect and a wrong candidate each cost, and the verifier keeps its own
wording, because a warning about losing work biases a verifier away from the
judgment it was asked to make.

Use these module responsibilities:

- `config`: parse and validate untrusted local configuration.
- `reviews_file`: read `reviews.json`, which names each type of review's engines,
  their order, the limits every review shares, and the rules that change them for
  the pull requests they match, and move the settings older releases kept in `.env`
  into one.
- `paths`: decide where configuration and state live, for a checkout or an
  installed copy, before any of it is read.
- `commands`: execute subprocesses and preserve failure output.
- `github`: perform GitHub reads and writes through explicit operations.
- `workspace`: create and clean exact detached PR-head worktrees.
- `engine`: define the common AI contract and adapter selection.
- `review`: construct bounded material and validate model responses.
- `review_plan`: decide which types of review a run does, in what order, and on
  which engines, with the code review always last.
- `check_logs`: bound and redact what a failed check's log says, and validate the
  checks level's reading of it.
- `injection_screen`: assemble what the injection screen reads, and keep only the
  passages it reports whose excerpt is in the source they name.
- `strikethrough`: read GitHub's rendering of a description and leave out what it
  strikes through, without a model.
- `secret_scan`: find credentials an added line commits by their shape, without a
  model, and keep their values out of everything shown.
- `action_bumps`: check Dependabot's bumps of actions pinned by commit against
  each action's own repository, without a model, so a verified one needs no
  sign-off as a review-policy change.
- `delivery`: format and send destination-specific messages.
- `comment_template`: load and render bounded, declarative GitHub comment
  templates without executing template code.
- `state`: coordinate one host and record confirmed delivery outcomes.
- `history`: record what each run did with each pull request, as a report that no
  decision reads, and read it back for `prwarden history`.
- `audit`: compare what the reviewer posted on GitHub with what state and history
  recorded, read-only, for `prwarden audit` and once a day from a live run.
- `status`: explain what PR Warden decided on one pull request and what its next
  run will do, read-only, for `prwarden status`. It asks the run's own decision,
  `cli.read_settled_head`, so the two cannot disagree about a settled head.
- `cli`: orchestrate the use cases and isolate failures per pull request.

Dependencies should point toward stable domain contracts. Provider and delivery
details stay at the edges; models and validation rules remain independent of a
specific CLI or destination.

## Data flow

The expected review flow is:

1. Load private configuration and resolve the authenticated GitHub identity.
2. Discover eligible PRs and immutable head SHAs.
3. Fetch complete GitHub change metadata, feedback, and exact-head checks.
4. Create a detached worktree for the selected head.
5. When the reviews file configures it, screen the pull request's own text for
   passages that address its reviewer, and print and record each one. The screen
   only reports: nothing it finds or fails on reaches another level, a delivery,
   the approval, or the exit code.
6. Run the advisory solution-design level, when enabled and not already settled
   for this pull request: generate design candidates, validate their citations,
   have the verifier judge each candidate by reference, re-fetch mutable PR state,
   and deliver confirmed notes as one pull-request comment. This level is keyed by
   pull request rather than by head, so a later push does not review the design
   again. Every fault here is contained to this level.
7. Read the code review rules from the base branch's tip, then generate and
   validate code-level candidate findings against repository evidence and those
   rules. At a later head the code level leaves out each file whose change an
   earlier head's review already read and passed under the same rules, as recorded
   in state, and reads the rest.
8. Adversarially verify candidates in a fresh model invocation. When the review
   found nothing and would approve but checks had failed, read why from the
   checks' own output with the checks level.
9. Re-fetch mutable PR state and feedback.
10. Restart against a newer head, up to the configured controller limit, or
    deliver only if the reviewed snapshot is still valid.
11. Record state only after a confirmed outcome.
12. Clean the temporary worktree on success and failure, and at the start of each
    run any an earlier, interrupted run left.
13. Append what the review did to the run's review history, whatever its outcome.

Each level is one reviewer invocation and one verifier invocation, sequentially, in
the order of the pull request's review plan, which always ends with the code level:
its approval is what a pull request is merged on, so the advisory notes are posted
before it. The plan is the run's, from `reviews.json`, unless the file's `rules`
match the pull request, by repository, author, label, or changed files; then those
rules, applied first to last, change which types run and on which engines, and the
command line's engine options change the result again. The checks level is the
exception on both counts: one invocation with no
verifier, outside that order, made only after a code review that found nothing and
would approve, either but for a failed check or beside failed checks GitHub does not
require. Each level carries its own engines in that plan, so a level is defined by
its prompt, schema, validation, and delivery route, and its provider configuration
is the plan's to give. Each type in `reviews.json` names its own engines: a review
stage and a verify stage, each a chain of up to four engines tried in order, the
first reviewing and each after it taking over when the one before fails at the
engine level, and each engine with its own model and effort. The checks level reads
failed checks rather than the change, on the engines of its own
`types.checks.review`, with no verifier, because the controller checks its reading
and a failed one costs only itself. The injection screen is outside the order too:
one invocation on its own `types.screen.review`, with no verifier, before every other
level, whose passages are reported and decide nothing. Levels
configured alike share their engines, so a verifier that handed over for one level
stays handed over for the pull request's other levels. The levels share no data,
which is what keeps the design level advisory.

## Design rules

- Prefer explicit domain types over loosely structured dictionaries at module
  boundaries.
- Keep pure parsing, formatting, validation, and decision logic separate from
  subprocess, filesystem, network, and delivery side effects.
- Inject or patch boundary operations in tests; do not hide external calls in
  constructors or global initialization.
- Make retry policy operation-specific. Read retries and model-output
  correction retries do not imply delivery-write retries.
- Bound prompts, diffs, findings, diagnostics, subprocess output, and Slack
  alerts. Refuse partial coverage when it could be mistaken for a complete
  review.
- Prefer atomic replacement and explicit state transitions for durable files.
- Design new state values so interrupted and uncertain outcomes remain
  distinguishable from confirmed success.

## Changing the architecture

An architectural change should document its trust boundary, failure modes,
idempotency behavior, compatibility impact, migration path, and tests. Update
the review specification when externally observable behavior changes.
