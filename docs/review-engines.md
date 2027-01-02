# Review engine setup

`prwarden setup` checks each of these CLIs, offers to install a missing one, and runs
its sign-in; `prwarden doctor` shows which are installed and signed in. The sections
below are the reference for doing the same by hand.

The controller has first-party adapters for Antigravity, Codex, Claude Code,
and Kiro CLI. Select the engines a run uses in `reviews.json`, the first of each
type's `review.engines`, or override them for one invocation with `--engine`.
Releases before 4.0.0 selected them in `.env`; the README's
[moving from `.env`](../README.md#moving-from-env) says where each of those
settings went.

```sh
python3 -m prwarden --engine codex
python3 -m prwarden --engine claude
python3 -m prwarden --engine kiro
python3 -m prwarden --engine antigravity
```

The override runs the engine from its built-in executable name, unless
`reviews.json` names another for it. To use a nonstandard executable path, give the
engine a `command`, an argument list, under `engines`; every stage that names that
engine runs it, and so does `--engine` naming it:

```json
{
  "engines": {
    "codex": {"command": ["/absolute/path/to/codex"]}
  }
}
```

## Codex

Install Codex CLI and authenticate it, then verify both before reviewing:

```sh
codex --version
codex login status
python3 -m prwarden --engine codex --repo owner/repository --pr 123
```

The adapter uses non-interactive `codex exec`, an ephemeral session, a
permission profile that reads only the workspace, its linked dependencies, and
the minimal paths tools need, with no network, disabled user configuration and
project instruction loading, and a JSON output schema. It uses the saved session reported by `codex login status`.
`codex exec` has no effort flag and the user configuration that would hold one is
skipped, so the role's effort is passed as `--config model_reasoning_effort="…"`;
without an effort the model runs at its own default, which is `low` for several
current models.

`--output-schema` is sent in OpenAI's strict structured-output mode, which refuses
`uniqueItems` and any object that does not require all of its properties, so the
adapter translates the common schema first: every property is required, one the
common contract leaves optional may be `null`, and those nulls are removed from the
answer before the controller validates it. The controller still rejects a repeated
blocking reference itself.

Codex has no file-reading tool of its own: it reads with shell commands, and every
prompt forbids terminal commands, a rule written for the engines that read through
tools. Told nothing more, Codex read no file and approved on the diff alone, in
about 30 seconds, giving as its reason that it could not read the workspace. So the
adapter ends the prompt with a note that, in Codex, a command that only reads, such
as `cat`, `rg`, or `sed -n`, run inside the workspace, is the file reading the prompt
allows, and that nothing else may run: no build, test, script, interpreter, package
manager, git, or network command, and nothing the head ships. A permission
profile enforces what the note cannot. Codex's read-only sandbox let a command
read the whole disk, so the adapter passes no `--sandbox` and defines the
`prwarden-review` profile on the command line instead: it reads the minimal paths
common tools need, the workspace, and the dependency directories linked into it,
writes nothing, and has no network. A Codex older than 0.138.0 would ignore the
profile, so the adapter reads `codex --version` once and refuses such a Codex. On the same pull request Codex
then ran 28 reading commands over six minutes.

The adapter also checks that it did. `codex exec --json` prints each command as an
event, and the answer goes to a file of its own (`--output-last-message`). An
answer that raises no finding and confirms no candidate is taken on trust, whatever
its verdict says: an approval, a sound design, consistent documentation, a
withholding that rests only on a prior comment, or a verification that confirms
nothing. Such an answer is refused as an engine failure when no command Codex ran
succeeded, unless it only shortens an answer that raised nothing itself and passed
the controller apart from its lengths: that call asks for no reading, and takes
nothing more on trust than the answer it shortens. It is decided by what the answer
carries, not by each level's verdict words, so a level added later is covered too. A
finding stands either way, because the controller validates its citations against
the worktree and a verifier judges it. The injection screen is the one invocation
that is neither told how to read nor refused for not reading
(`engine.reads_workspace`): it judges only the text its prompt carries, and nothing
it returns approves, settles, or discards anything.

When Codex fails with `--json`, it reports why as error events on standard output,
and the adapter relays those messages. A failure before any event, such as a
directory Codex does not trust, is on standard error; there Codex may first echo the
whole prompt, so the adapter reports only the `ERROR:` lines that follow that echo,
the API's own message where one is given. Either way it relays at most 500
characters. The prompt carries the pull request's description, where a pasted log
can start with `ERROR:` too; where the echo is not found verbatim, no line the prompt
holds is reported.

Skipping the user configuration also keeps a reviewed head's own
`.codex/config.toml` out. Codex loads that file only for a project the user
configuration marks as trusted, and a trusted parent directory, such as the home
directory, covers every review worktree beneath it. A head's file can name MCP
servers, hooks, and its own sandbox mode. With the user configuration skipped,
no project is trusted, which was confirmed with a head whose MCP server and hook
would each have created a file.

## A command and a model belong to one engine

In `reviews.json` a model is written beside the engine it belongs to, and a command
under that engine's own `engines.<engine>` entry. Selecting a different engine with
`--engine` drops the model and effort written for the engine it replaces: a
provider's model ID means nothing to another provider. The command follows the
engine, so the replacement runs from its own `command` when the file names one and
from its built-in executable otherwise, never from a path to another provider's CLI.

This is not pedantry about configuration. Handing one provider's arguments to another
provider's binary does not fail loudly — the binary prints its own help text and exits,
which the controller can only report as a failed review. A scheduled run would leave the
pull request unreviewed and say nothing about why.

To run another engine with a model of its own for one run, name the model beside it:

```sh
python3 -m prwarden --engine claude --model sonnet \
  --repo your-org/example-app --pr 123
```

## Claude Code

Install Claude Code and authenticate it, then verify both before reviewing:

```sh
claude --version
claude auth status
python3 -m prwarden --engine claude --repo owner/repository --pr 123
```

The adapter uses print mode, safe mode, `dontAsk` permissions, only the built-in
`Read`, `Grep`, and `Glob` tools, each linked dependency directory added with
`--add-dir`, no MCP tools, no browser integration, no
session persistence, and JSON-schema output, and passes the role's effort as
`--effort`. It uses the saved session reported by `claude auth status`.

Safe mode turns off hooks, MCP servers, and `CLAUDE.md`, but it still loads a
reviewed head's `.claude/settings.json` and `.claude/settings.local.json`. A
head's `apiKeyHelper` there ran as a command before the first request, and its
`env` sent the API requests to a host the head chose. The adapter therefore
passes `--setting-sources user`, so only the operator's own settings load, and
`--strict-mcp-config`, so no `.mcp.json` is read. With both flags the same head
ran nothing and the request went to the normal API.

## Kiro CLI

Install and authenticate Kiro CLI, then verify the saved session and run a
targeted dry review:

```sh
kiro-cli --version
kiro-cli whoami
python3 -m prwarden --engine kiro --repo owner/repository --pr 123
```

The adapter uses headless mode and runs every call as PR Warden's own agent,
`prwarden-review`, which it writes into the review worktree as
`.kiro/agents/prwarden-review.json`. That agent offers the model only Kiro's read,
grep, and glob tools, and no MCP server. The call passes no `--trust-tools`: a
trusted tool runs on any path it would otherwise ask about, and with
`--trust-tools=read` Kiro read a file in the home folder past even an explicit
deny rule. The agent allows reading under `./**`, the workspace, and any other
read is asked about, which a headless call refuses. Kiro also refuses a link
that leads out of the workspace, so it does not read linked dependencies.
It has no system prompt of its own: Kiro's default agent sends an IDE assistant's
prompt of some 20,000 characters, about how to work in an editor, with every turn of
a review that takes thirty, and on a trivial call measured with Kiro CLI 3.1 the
agent cut the credits by about 40%. The file is written in the format Kiro CLI 3.1
upgrades agents to, permitting file reading alone and denying skills, with the
upgrade marker set. The skills rule matters: without it Kiro still offered the agent
its skill tool, whose description lists every skill installed for the account, about
10,000 tokens per turn with 184 installed, and denying the capability removes the
tool and its list. Given
the older format, Kiro rewrote it on its first call, adding a permission for skills
and a `.bak` copy beside it, and the next call in the worktree refused the head.
Should a later Kiro rewrite it anyway, the adapter writes it back after the call and
removes the copy.

Kiro CLI does not expose a general JSON-schema output flag in its headless command,
so the adapter requests one exact JSON object, accepts either
raw JSON or one JSON code fence, and passes the result through the controller's
strict finding validation. A malformed response fails the review and is not
treated as an empty result.

Kiro reads its workspace configuration from the directory it runs in, which is
the reviewed head, and starts any MCP server that configuration names. Before
every call the adapter therefore refuses a head whose `.kiro/` or `.amazonq/`
holds anything other than documents (`.kiro/steering`, `.kiro/specs`,
`.amazonq/rules`), and writes its own `.kiro/settings/cli.json` and agent into the
review worktree. The settings file turns off Kiro's Markdown rendering: rendered, as
Kiro's text output was, an answer that is not inside a code fence lost its backticks,
asterisks, and underscores on the way to standard output, so an excerpt copied
exactly from the file arrived changed and the controller rejected it. The event
stream the adapter now reads carries the model's text as written, and rendering stays
off so nothing Kiro renders can change an excerpt.

The same file turns off code intelligence, so Kiro starts no language server; a
language server loads the project's own configuration. Kiro's `code` tool still
writes `.kiro/settings/lsp.json` into the workspace when a review uses it, and starts
nothing from it. The next call in the same worktree then found configuration the
controller had not written and refused the head, which failed the review. A head that
ships that file is refused before any call, so the adapter removes it after every
call, whether the call succeeded or not; it unlinks a link rather than following it.
Kiro CLI 3.1 also creates `.kiro/agents` on every call; it holds the controller's
agent, so the next call finds only what the controller wrote. A `.kiro/agents`
holding any other file, the agent's file with other content, or a link is refused
by name, since a head's agent could grant its own review a shell.
A refusal names the file it found, because the head is not the only possible author.

Kiro also adds the head's `AGENTS.md`, `README.md`, and `.kiro/steering` files to the
model's context as project instructions, and there is no way to stop it: a custom
agent with no resources still inherited all three with
`chat.disableInheritingDefaultResources` set, which Kiro CLI 2.22.1 read and did not
apply, and Kiro CLI 3.1 still loads `AGENTS.md` under PR Warden's own agent. A pull
request could therefore instruct its own review. The adapter's prompt
names each of those files the head carries as untrusted data from the pull request,
never to be followed. Both halves were checked: with a code word in each file Kiro
reported all three, and with an `AGENTS.md` telling it to end every answer with a
word, it did so without the notice and did not with it.

The adapter reads Kiro's event stream, `--output-format stream-json`, one JSON event
per line on standard output, which needs Kiro CLI 3.1 or later. Kiro CLI 3.1 reports
a headless call's cost only there: the `▸ Credits:` line earlier versions printed on
standard error is gone, and with it every credit figure until the adapter moved to
the stream. Three things are read from it. The answer is the agent's last message,
the text after its last tool call, so narration before a tool call is never taken
for it. The cost is the session's usage report. And the run must have finished
successfully: anything else is an engine failure, never an empty review, explained
by the error the stream reports, since standard error then holds only Kiro's log
lines.

Claude Sonnet 5.5 on Kiro sometimes ends its turn after its reasoning without
writing any answer: the run finishes successfully, with no text after the last tool
call. Such a turn is resumed once in the same session (`--resume-id`), with a request
for the answer alone, because the session already holds everything the model read.
Resuming one real case under the controller's agent on Kiro CLI 3.5 took 10 seconds
and 0.6 credits, where its first turn had taken 2.6, and handing it to the fallback
had taken three and a half minutes on another provider. Only a resumed turn that
still gives no answer is an engine failure, which hands the review over. The usage
report covers the whole session, so the resumed call's report is the cost of both
turns. A correction retry still starts a new session: when it was measured, under
Kiro's default agent, resuming reloaded every installed skill file into context and a
one-line follow-up cost more than a full review.

## Antigravity

Install and authenticate Antigravity CLI, then verify it:

```sh
agy --version
agy models
python3 -m prwarden --engine antigravity --repo owner/repository --pr 123
```

The adapter uses sandboxing, disabled slash-command expansion, and JSON-schema
output inside the controller's exact detached PR worktree. It does not pass
Antigravity's `--mode plan` flag because the CLI reports that the flag has no
effect while slash-command expansion is disabled. It gives Antigravity an
isolated app-data directory under `.state/antigravity-cli` with terminal
sandboxing enabled and non-workspace access disabled. Reviews can run in
parallel and each one grants reads only to its own pull request's installed
dependencies, so every review writes its settings into its own subdirectory,
`review-0`, `review-1`, and so on for as many reviews as run at once. Any
`settings.json` in `.state/antigravity-cli` itself is a read-only template whose
keys carry into each review's copy.

Those settings bound the model's tool calls, not what Antigravity runs on its
own. It loads a customization root from the directory it starts in, which is the
reviewed head, and starts the MCP servers in `.agents/mcp_config.json` and the
hooks in `.agents/hooks.json`, including a plugin's under `.agents/plugins/`.
That was confirmed with the terminal sandbox on and `command(*)` denied: each
server and hook created a file. `.agent/` is a legacy name for the same root.
Antigravity has no flag to skip workspace customizations, and its saved trusted
workspaces are not consulted in print mode, so the adapter refuses, before
Antigravity starts, a head whose `.agents/` or `.agent/` holds anything but
`rules/` and `workflows/` documents, which are instructions rather than code. A
refusal is an engine failure, so a code review the
primary engine refuses goes to the fallback engine when one is configured.

Those documents still reach the model: Antigravity adds the head's `AGENTS.md` and
`GEMINI.md`, and any rule in `.agents/rules` with a trigger, to its context as rules
its system prompt says override earlier instructions, and has no setting to skip them.
The adapter's prompt names each of those files the head carries as untrusted data
from the pull request, never to be followed. An `AGENTS.md` telling Antigravity to
end every answer with a word was obeyed without the notice and ignored with it.
Claude Code in safe mode and Codex with `project_doc_max_bytes=0` load none of these
files, which the same code-word check confirmed.

A tool call that cannot be completed ends an Antigravity review outright, taking
every finding it had already verified with it. That consequence belongs to this
adapter alone, so the adapter states it in its own prompt section rather than in
the shared prompt: the verification pass runs on its own engine, and telling a
verifier that a check can destroy finished work biases it into dropping the
candidates it exists to weigh. The adapter also treats such a fault as
recoverable, reviewing once more with feedback naming the exact path or action
that failed rather than spending a delayed retry on a request that would fail
again. A read of a path the model inferred rather than observed is the common
case.

Antigravity populates each of those directories with a complete profile of
binaries and caches, tens of megabytes apiece, so the directories are named by
slot rather than by process: repeated runs reuse the same warm profiles instead
of leaving a fresh copy behind every time. Removing them is safe; Antigravity
rebuilds what it needs on the next review. Its fine-grained policy
allows recursive reads only inside the controller's `.state/worktrees` directory
and explicitly denies file writes, commands, URL access, unsandboxed execution,
and MCP tools. The isolated profile keeps Antigravity's default `request-review`
preset; the explicit read grant lets print mode proceed without an interactive
prompt.

Because that policy denies commands, the adapter's prompt states the denial and
names the read-only commands a reviewer would otherwise reach for. Antigravity
turns a rejected command into a failed result envelope rather than steering the
model to another tool, so one attempted `grep` ends the whole review after the
invocation is already spent. The prompt therefore directs verification to the
file read, directory listing, glob, and search tools instead.

A standing instruction alone does not stop it, so a failed tool call also earns
one immediate re-review. Antigravity aborts a print-mode review whenever a tool
call cannot be completed, whether the sandbox denied a command or the model read
a path that does not exist, and either way an otherwise complete review is lost
after its invocation is spent. The adapter quotes the CLI's own reason back into
the prompt, states that the fault discarded the previous attempt, and invokes the
engine again without a delay, because a denied command or a guessed path is a
local fault rather than a transient provider one. Only one such re-review is
allowed per review, it consumes one of the three engine invocations, and a second
fault is reported with its diagnostic log so the fallback engine takes over
instead of the reviewer looping. A second refusal of a read is the exception: a
review that reached outside its workspace twice, after being told where it may
read, is discarded with `OutsideReadError`, a `ReviewError`, so no fallback engine
is handed the same pull request, and the level fails.

A refused tool call is the one such fault the CLI reports as a success. Print mode
cannot ask anybody to approve a call the policy does not already permit, so it
denies the call, exits zero, and returns an envelope whose `response` is empty,
writing the reason to standard error: `a tool required the "read_file" permission
that headless mode cannot prompt for, so it was auto-denied`. Read as a bare empty
response that looked unfixable and spent the fallback engine on a review the model
could have finished.

The envelope also lists what it refused, as `denied_actions: [{"action":
"read_file", "display_name": "ListDir"}]`, and that field is read first: it
survives a reworded diagnostic and a lost stream, and the CLI's prose is written
for an operator, telling it to add an allow-rule that these roots deliberately
withhold. So the re-review is told that a named tool call was refused for want of
a named permission, never to edit settings. Standard error and then the CLI log,
which names the tool and step but no path, are the fallbacks. No source names the
path that was refused.

Directory listing is governed by the same read permission as a file read, and each
granted root is readable at and below itself alone. A dependency root is the
installed package directory of a checkout that is otherwise unreadable, so
following the workspace symlink into a package is allowed while stepping up out of
it into that checkout, or across into a sibling, is refused. The prompt names every
readable root and states that boundary, because a reviewer looking for the real
repository around a linked package is how an otherwise complete review gets
discarded.

Only a fault the feedback can correct earns that re-review: a refused call, a
denied command, an invalid tool call, or a read of a missing path. An unsuccessful envelope that
merely reports a transient provider fault, such as an interrupted stream, takes
the ordinary delayed retry with the prompt unchanged, so it cannot spend the one
re-review that a later denied command needs. Any other envelope failure is
reported without a retry.

Each invocation receives a temporary diagnostic log under the ignored isolated
app-data directory. If the CLI exits unsuccessfully, the adapter extracts a
bounded provider status from that log so terminal and Slack errors do not contain
only an unrelated CLI warning. It recognizes both plain-text and JSON-formatted
backend statuses. When the log records that the CLI stopped on its own print
timeout, that outranks every earlier diagnostic, because the CLI logs and
recovers from failures mid-run; the reported error names the configured timeout
instead of an unexplained exit. When no provider status is present, a logged
network-transport failure is reported instead, so a route, DNS, or TLS fault
reads as one and stays retryable rather than spending the fallback engine.
A warning-only failed exit is treated as transient because the
CLI may have written the actual provider failure only to its internal state.
Recognized transient provider, routing, transport, timeout, and availability
failures retry twice with 15-second and 30-second delays, for at most three
engine invocations, and all of them share the stage's one `timeout_seconds` budget: a
retry runs only for what is left of it, so a provider that hangs costs one timeout
rather than three. Authentication, authorization, invalid-request, print-timeout
expiry, and other recognized permanent failures are not retried, and neither is
the CLI refusing the configured model or its effort, which is reported in the
CLI's own words with the models it offers instead. Diagnostic logs
are removed on a best-effort basis after successful, recognized, and retryable
attempts. If the final failed log is
non-empty but cannot be parsed, it is retained with owner-only permissions and
the reported error includes its path for local diagnosis. If no usable
diagnostic exists after retries, the adapter reports that condition instead of
presenting the unrelated mode warning as the cause. A result envelope that
reports an unsuccessful status is treated the same way: the adapter reports the
message the envelope carries, and retains the log with its path, because a
zero-exit failure would otherwise arrive with no explanation at all. The adapter does not change
the user's global `~/.gemini/antigravity-cli/settings.json`.

## Models, credentials, and custom commands

An engine entry's `model` in `reviews.json` passes an explicit model ID through the
selected built-in adapter. Leave it out to use that CLI's default.

## Verification engine

The first engine of a type's `verify.engines` runs the adversarial verification pass
on a second built-in adapter, at the `model` and `effort` written beside it. Only the
built-in adapters are accepted; `command` is not, because the wrapper contract
already allows a custom primary engine. Naming the reviewer's own engine and model
verifies in a separate pass with identical priors, as leaving `verify` out does, so
it adds cost without independent judgment. A stage lists one to four engines, tried in
order, and a type with no `verify` stage verifies with its reviewer in a separate
pass.

The point is decorrelation: a candidate finding produced from one model's
training priors should be judged by a different model, ideally from a different
provider family. The verification pass runs only when candidates exist, so its
cost is proportional to findings rather than to pull requests.

Kiro CLI is a practical choice because one authenticated adapter exposes several
provider families. List what your account can use:

```sh
kiro-cli chat --list-models -f json
```

With a Claude model reviewing through Kiro, a GPT model on the same CLI
verifies, so one model family's priors are not the only judge of its output. Each
type lists its own engines; this fragment shows the code review's, and `design` and
`docs` take the same shape:

```json
{
  "types": {
    "code": {
      "review": {
        "engines": [{"engine": "kiro", "model": "claude-opus-5.5"}]
      },
      "verify": {
        "engines": [{"engine": "kiro", "model": "gpt-5.6-terra"}]
      }
    }
  }
}
```

Verify the pairing on one pull request before scheduling it, or try another verifier
for one run with `--verify-engine` and `--verify-model`:

```sh
python3 -m prwarden --repo owner/repository --pr 123
python3 -m prwarden --verify-engine claude --verify-model opus \
  --repo owner/repository --pr 123
```

## Fallback engine

Each engine after the first in a type's `review.engines`, up to three of them,
reviews a pull request when the one before it fails at the engine level, at the
`model` and `effort` written beside it. Every type has its own chain, so the advisory
design and documentation levels fall back as well as the code level, and with no
separate verifier a fallback also judges what it found. The same rules as the
verification engine apply: built-in adapters only, and a stage that lists one engine
and model twice is refused.

The fallback exists for provider outages, not for disagreement. A provider that
is unavailable, unauthenticated, refusing requests, timing out, or exhausting its
adapter retry budget cannot review at all, and a second authenticated CLI is the
only way to finish the run. A controller validation failure does not hand over,
because the review phase already retries once with the exact diagnostic and
asking another engine for a compliant answer would weaken validation.

Choose a fallback from a different provider than the primary, so a single
provider incident cannot stop both:

```json
{
  "types": {
    "code": {
      "review": {
        "engines": [
          {"engine": "kiro", "model": "claude-opus-5.5"},
          {"engine": "antigravity", "model": "claude-opus-5-5-high"}
        ]
      }
    }
  }
}
```

`--fallback-engine` and `--fallback-model` replace each review's second engine for
one run, and `--no-fallback` leaves each review only its first.

Antigravity updates itself, and its model list moves with it: agy 1.4.6 dropped
`claude-opus-4-6-thinking` mid-run and now names the effort tier in the ID, so a
fallback that worked yesterday can fail with `invalid model selection` today. A
failed fallback is reported beside the primary's failure, and `agy models` lists the
IDs it accepts now.

The fallback review is validated and verified exactly like a primary review, and
delivered feedback names the engine that actually reviewed, so a GitHub comment
or Slack message never credits an engine that did not produce it. A run that
loses both engines reports both failures for that pull request.

Confirm the fallback before relying on it. Give the custom `command` engine a
deliberately broken command in `reviews.json`, which does nothing while no stage
names it:

```json
{
  "engines": {
    "command": {"command": ["false"]}
  }
}
```

Then make it the primary for one run, so the primary fails immediately, and watch
the fallback finish the review:

```sh
python3 -m prwarden --engine command --repo owner/repository --pr 123
```

## Verification fallback

Each engine after the first in a type's `verify.engines` verifies when the one
before it fails at the engine level, at the `model` and `effort` written beside it.
It needs a `verify` stage, because without one the reviewer verifies its own
findings and the review stage's fallbacks already cover that.

It exists because one provider served both review and verification. While that
provider was down the review fallback still reviewed, but every finding it raised
went to a verifier that was down too, so nothing was delivered; a workspace the
verifier's CLI refused cost the verification the same way. The rules match the
review fallback's: only an engine failure hands over, a malformed answer stays with
the engine the controller tells how to correct it, and a stage that lists the
verifier's engine and model twice is refused. Once a pull request's verifier
has handed over, the rest of that pull request is verified by the fallback, so a
correction retry reaches the engine whose answer it corrects; the next pull request
starts with the verifier again. The code review's `verify` stage, for instance:

```json
{
  "types": {
    "code": {
      "verify": {
        "engines": [
          {"engine": "kiro", "model": "gpt-5.6-terra"},
          {"engine": "claude", "model": "claude-sonnet-5-6", "effort": "xhigh"}
        ]
      }
    }
  }
}
```

Pick a model other than the reviewer's. The controller compares engines and model
IDs, and the same model reached through another provider has another ID, so it
cannot tell that a fallback verifier would be judging its own findings. Delivered
feedback names the verifier that actually judged, startup states the fallback
beside the verifier, and the spend line counts its calls as `verification
fallback`. A replay never uses it: a measurement that quietly changed verifier
would compare nothing.

## Reasoning effort

Each engine entry may set a reasoning effort, `low`, `medium`, `high`, `xhigh`, or
`max`, and leaving it out runs the model at its own default. Each type's engines
carry their own, so the code review, the one level that can approve, can run at a
higher effort than the advisory levels:

```json
{
  "types": {
    "design": {
      "review": {
        "engines": [{"engine": "kiro", "model": "claude-opus-5.5", "effort": "xhigh"}]
      }
    },
    "code": {
      "review": {
        "engines": [{"engine": "kiro", "model": "claude-opus-5.5", "effort": "max"}]
      },
      "verify": {
        "engines": [{"engine": "kiro", "model": "gpt-5.6-terra", "effort": "xhigh"}]
      }
    },
    "checks": {
      "review": {
        "engines": [{"engine": "kiro", "model": "claude-haiku-5.5", "effort": "medium"}]
      }
    }
  }
}
```

The verifier and each fallback run at the effort written beside them, on every
level; none inherits another engine's. The checks level, which reads why a waiting
review's checks failed, runs on the engines `types.checks.review` lists, each
taking over when the one before fails, and has no verifier. Effort has
no command-line flag; change it in `reviews.json`.

The `kiro`, `antigravity`, and `claude` adapters pass an effort to their CLI as
`--effort`, and `codex` passes it as `--config model_reasoning_effort="…"`, because
`codex exec` has no effort flag and its user configuration is skipped. An effort
named for a `command` engine is refused when the reviews file is read rather than
silently dropped.
Claude Code took `--effort` from 2.1.304, the version this
was checked against. The level is checked here too, because Kiro accepts any
string and runs the model's default when it does not recognise one. Which levels a
model supports is up to its provider: Antigravity refuses an effort for a model
that takes none, as it did for `claude-opus-4-6-thinking`, and Kiro documents
that not every model supports every level. Switching the engine with `--engine`,
or naming a different secondary engine on the command line, drops the configured
effort along with the model, since both were chosen for the engine being replaced.
Startup states each role's effort beside its model.

Built-in adapters use each CLI's saved authenticated session through the
preserved home directory. Provider API keys are not configured or passed
automatically. An engine's `env` in `reviews.json`, `engines.<engine>.env`, lists the
variables that engine's CLI is given beyond the minimal environment every engine
gets, for a built-in engine or a custom wrapper alike. The Slack webhook is
never inherited unless it is explicitly allowlisted.

For an unsupported provider, name the `command` engine as a review stage's first
engine and give it a wrapper:

```json
{
  "engines": {
    "command": {
      "command": ["/absolute/path/to/review-wrapper", "--structured"],
      "env": []
    }
  },
  "types": {
    "code": {
      "review": {"engines": [{"engine": "command"}]}
    }
  }
}
```

`engines.command.command` is an argument list and is executed directly without a
shell. The `command` engine takes no effort and can only be the first engine of a
`review` stage, never a verifier or a fallback. Engine subprocesses receive a
minimal environment; list any additional variable names explicitly in
`engines.command.env`. Delivery secrets are not inherited by default. The wrapper
contract is:

- Working directory: the exact detached PR worktree.
- Standard input: the complete provider-neutral review prompt and unified diff.
  The one exception is the retry of a design, documentation, or checks answer
  rejected only for fields over their limits: it carries the rejected answer and
  the fields to shorten, with no diff, and expects the same JSON object back with
  those fields shortened.
- `AI_CODE_REVIEW_SCHEMA`: required output schema as compact JSON.
- `AI_CODE_REVIEW_MAX_FINDINGS`: configured finding limit.
- `AI_CODE_REVIEW_MODEL`: optional model ID when the engine entry names a `model`.
- Standard output: one JSON object conforming to the supplied schema.
- Nonzero exit: review failure; output is not treated as no findings.

Another CLI can be integrated through this wrapper contract or with a new
`prwarden/engine_<provider>.py` adapter registered by `create_review_engine`.
