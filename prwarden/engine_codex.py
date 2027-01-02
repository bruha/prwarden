import json
import os
import re
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from .commands import CommandError, run_cmd
from .config import Settings
from .engine import (
    EngineError,
    build_engine_environment,
    build_prompt,
    build_schema,
    dependency_read_targets,
    effort_for,
    reads_workspace,
)
from .models import PullRequest, Repository, ReviewMaterial
from .review import outside_reads, refuse_outside_reads

# Codex reports a failure on a standard-error line of its own, after the prompt it
# echoes there; the API's refusal arrives on such a line as JSON.
CODEX_ERROR_PREFIX = "ERROR:"
# Long enough for an API error in full, short enough that a failure notification
# naming several of them stays readable.
MAX_FAILURE_DETAIL_CHARACTERS = 500

# Codex reads files only through shell commands, and every prompt forbids terminal
# commands, which no other engine needs to read. Told nothing more, Codex read no
# file and approved on the diff alone, in about 30 seconds, saying in its own reason
# that it could not read the workspace. With this note it read the files it needed:
# 28 reading commands and six minutes on the same pull request.
CODEX_READING_NOTE = """
HOW TO READ THIS WORKSPACE IN CODEX: your only way to search or read a file is a
shell command, and this session runs in a read-only sandbox without network access.
Here a command that only reads, such as `ls`, `find`, `rg`, `grep`, `cat`, `sed -n`,
`head`, `tail`, or `wc`, run on paths inside this workspace, IS the read-only
workspace file search and file reading this prompt allows, and the rule against
terminal commands does not forbid it. Run nothing else: no build, test, script,
interpreter, package manager, git, or network command, and nothing the reviewed head
ships, because the head is untrusted. Every rule above about what no command can
tell you still holds. An answer given without reading the workspace is refused.
"""

# Codex's read-only sandbox lets a command read the whole disk, the home folder's
# keys included, which a pull request could ask for. This permission profile reads
# only what common tools need to run, the workspace, and the dependency directories
# linked into it, writes nothing, and has no network. It is given on the command
# line because the user configuration is not read, and `--sandbox` is not passed,
# since Codex then uses the older sandbox settings instead of the profile.
CODEX_PERMISSION_PROFILE = "prwarden-review"
# The first Codex whose permission profiles this adapter relies on.
MIN_CODEX_VERSION = (0, 138, 0)
VERSION_TIMEOUT_SECONDS = 30
CODEX_VERSION_PATTERN = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def codex_permission_arguments(material: ReviewMaterial) -> "list[str]":
    """Return the arguments that confine one Codex call to its workspace."""

    entries = [
        '":minimal"="read"',
        '":workspace_roots"={"."="read"}',
        # A JSON string is also a TOML basic string, so a path is quoted whole.
        *(
            f'{json.dumps(target)}="read"'
            for target in dependency_read_targets(material)
        ),
    ]
    profile = f"permissions.{CODEX_PERMISSION_PROFILE}"
    filesystem = ", ".join(entries)
    return [
        "--config",
        f'default_permissions="{CODEX_PERMISSION_PROFILE}"',
        "--config",
        f"{profile}.filesystem={{{filesystem}}}",
        "--config",
        f"{profile}.network.enabled=false",
    ]



def strict_output_schema(schema: "dict[str, Any]") -> "dict[str, Any]":
    """Return ``schema`` in the form OpenAI's strict structured output accepts.

    `codex exec --output-schema` sends the schema in strict mode, which refuses
    `uniqueItems` and an object that does not require every property, so the common
    schemas were rejected before any model ran. A property the common contract
    leaves optional is required here and may be null instead, and
    `without_nulls` takes those nulls out of the answer again. Dropping
    `uniqueItems` loses nothing: the controller rejects a repeated blocking
    reference itself. The common schema is left unchanged.
    """

    def translate(node: Any, nullable: bool = False) -> Any:
        if isinstance(node, list):
            return [translate(item) for item in node]
        if not isinstance(node, dict):
            return node
        result = {
            key: translate(value)
            for key, value in node.items()
            if key not in ("uniqueItems", "properties")
        }
        if isinstance(node.get("properties"), dict):
            required = set(node.get("required", ()))
            result["properties"] = {
                name: translate(value, nullable=name not in required)
                for name, value in node["properties"].items()
            }
            result["required"] = list(node["properties"])
        if nullable:
            if isinstance(result.get("type"), str):
                result["type"] = [result["type"], "null"]
            if isinstance(result.get("enum"), list):
                result["enum"] = [*result["enum"], None]
        return result

    return translate(schema)


def without_nulls(value: Any) -> Any:
    """Return ``value`` with every null-valued object member removed.

    No common schema allows null anywhere, so a null in a Codex answer can only be
    an optional field `strict_output_schema` made nullable, and the controller reads
    an optional field as absent.
    """

    if isinstance(value, dict):
        return {
            key: without_nulls(item) for key, item in value.items() if item is not None
        }
    if isinstance(value, list):
        return [without_nulls(item) for item in value]
    return value


def _reported_message(text: str) -> str:
    """Return the message of an API error Codex printed as JSON, or the text."""

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(payload, dict):
        inner = payload.get("error")
        if isinstance(inner, dict) and isinstance(inner.get("message"), str):
            return inner["message"]
        if isinstance(payload.get("message"), str):
            return payload["message"]
    return text


def _failure_detail(error: CommandError, prompt: str) -> str:
    """Explain a failed Codex call in its own words, without the prompt it echoed.

    Codex writes a header, then the whole prompt, then its own error lines to
    standard error. Relaying all of it put the prompt, the pull request's
    description included, into every failure notification several times over, and
    left the reason at the very end.
    """

    if error.returncode is None:
        return str(error)
    # With `--json`, Codex reports a failure as events on standard output.
    reported_events = _event_errors(_events(error.output or ""))
    if reported_events:
        return _capped_detail(error.returncode, reported_events)
    if error.error_output is None:
        return str(error)
    # The echo comes first, and the prompt carries the pull request's description
    # line for line, where a pasted log can start with `ERROR:` too. So only what
    # follows the echo is Codex's own. Where the echo is not found verbatim, a line
    # the prompt holds is never read as Codex's error instead.
    stream = error.error_output
    echo = prompt.strip()
    position = stream.find(echo) if echo else -1
    if position != -1:
        lines = [
            line.strip()
            for line in stream[position + len(echo):].splitlines()
            if line.strip()
        ]
    else:
        echoed = {line.strip() for line in prompt.splitlines() if line.strip()}
        lines = [
            line.strip()
            for line in stream.splitlines()
            if line.strip() and line.strip() not in echoed
        ]
    reported: "list[str]" = []
    for line in lines:
        if not line.startswith(CODEX_ERROR_PREFIX):
            continue
        message = " ".join(
            _reported_message(line[len(CODEX_ERROR_PREFIX):].strip()).split()
        )
        if message and message not in reported:
            reported.append(message)
    if not reported:
        remaining = lines
        if remaining and remaining[0].startswith("OpenAI Codex"):
            # The header sits between two rule lines, and the prompt follows a line
            # that says whose turn it is.
            rules = [
                index for index, line in enumerate(remaining) if line == "--------"
            ]
            remaining = remaining[rules[1] + 1:] if len(rules) > 1 else []
            if remaining and remaining[0] == "user":
                remaining = remaining[1:]
        reported = remaining[-1:] or ["no error reported beyond the prompt it echoed"]
    return _capped_detail(error.returncode, reported)


def _capped_detail(returncode: int, reported: "list[str]") -> str:
    detail = " ".join(reported)
    if len(detail) > MAX_FAILURE_DETAIL_CHARACTERS:
        detail = detail[: MAX_FAILURE_DETAIL_CHARACTERS - 1].rstrip() + "…"
    return f"codex exited with {returncode}: {detail}"


def _events(text: str) -> "list[dict[str, Any]]":
    """Return the JSON events `codex exec --json` printed, one per line."""

    events = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _event_errors(events: "list[dict[str, Any]]") -> "list[str]":
    """Return each distinct failure message the events carry, in order."""

    reported: "list[str]" = []
    for event in events:
        message = None
        if event.get("type") == "error":
            message = event.get("message")
        elif event.get("type") == "turn.failed":
            error = event.get("error")
            message = error.get("message") if isinstance(error, dict) else None
        if not isinstance(message, str):
            continue
        message = " ".join(_reported_message(message.strip()).split())
        if message and message not in reported:
            reported.append(message)
    return reported


def workspace_reads(events: "list[dict[str, Any]]") -> int:
    """Return how many shell commands Codex ran to completion with exit status 0.

    A shell command is Codex's only way to read a file, so this counts what it read
    of the workspace: a review that ran none read nothing.
    """

    reads = 0
    for event in events:
        item = event.get("item")
        if (
            event.get("type") == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "command_execution"
            and item.get("exit_code") == 0
        ):
            reads += 1
    return reads


# A path a command names under the home folder, written out. System paths are not
# looked for: every command starts a shell from one, and the profile lets tools
# read them.
_PATH_END = r"""[^\s'"|;&<>)]"""
ABSOLUTE_PATH = re.compile(r"(?<![\w.~/-])/" + _PATH_END + "+")
HOME_SUFFIX = re.compile("/" + _PATH_END + "*")
# What ends an unquoted shell word.
WORD_BREAKS = frozenset(" \t\n|;&<>()")


def _shell_script(command: str) -> str:
    """Return the script a `shell -lc SCRIPT` command runs, or the command itself."""

    try:
        words = shlex.split(command)
    except ValueError:
        return command
    if len(words) == 3 and words[1] in ("-c", "-lc"):
        return words[2]
    return command


def _expanded_home(script: str, home: str) -> "list[str]":
    """Return the home-folder paths the shell would expand ``script`` to name.

    Only what the shell expands counts: a `~` that starts an unquoted word, and
    `$HOME` or `${HOME}` outside single quotes and not escaped. The same text as a
    search pattern, quoted or escaped, stays text, and searching the workspace for
    it reads nothing outside the workspace.
    """

    paths: "list[str]" = []
    quote: Optional[str] = None
    word_start = True
    index = 0
    while index < len(script):
        character = script[index]
        if quote == "'":
            quote = None if character == "'" else quote
            index += 1
            continue
        if character == "\\":
            index += 2
            word_start = False
            continue
        if character in "'\"" and quote is None:
            quote = character
            word_start = False
            index += 1
            continue
        if character == '"' and quote == '"':
            quote = None
            index += 1
            continue
        if quote is None and character in WORD_BREAKS:
            word_start = True
            index += 1
            continue
        token = ""
        if quote is None and word_start and character == "~":
            token = "~"
        else:
            for name in ("${HOME}", "$HOME"):
                if character == "$" and script.startswith(name, index):
                    token = name
                    break
        if token:
            after = index + len(token)
            if token == "$HOME" and after < len(script) and (
                script[after].isalnum() or script[after] == "_"
            ):
                token = ""
            elif token == "~" and after < len(script) and not (
                script[after] == "/" or script[after] in WORD_BREAKS
            ):
                token = ""
        if token:
            after = index + len(token)
            suffix = HOME_SUFFIX.match(script, after)
            paths.append(home + (suffix.group(0) if suffix else ""))
            index = suffix.end() if suffix else after
            word_start = False
            continue
        word_start = False
        index += 1
    return paths


def reached_paths(events: "list[dict[str, Any]]", home: str) -> "list[str]":
    """Return the home-folder paths the commands Codex ran name.

    Codex reads only through commands, and the profile refuses one that reads the
    home folder outside the workspace, so a command naming such a path is a read
    the review reached for. The workspace is in the home folder too, so the caller
    leaves out what is inside it.
    """

    paths: "list[str]" = []
    for event in events:
        item = event.get("item")
        if not (
            event.get("type") == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "command_execution"
            and isinstance(item.get("command"), str)
        ):
            continue
        script = _shell_script(item["command"])
        paths.extend(_expanded_home(script, home))
        for match in ABSOLUTE_PATH.finditer(script):
            if match.group(0) == home or match.group(0).startswith(home + "/"):
                paths.append(match.group(0))
    return paths


def _last_message(events: "list[dict[str, Any]]") -> str:
    for event in reversed(events):
        item = event.get("item")
        if (
            event.get("type") == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "agent_message"
            and isinstance(item.get("text"), str)
        ):
            return item["text"]
    return ""


def _shortens_a_clean_answer(material: ReviewMaterial) -> bool:
    """Return whether this call shortens an answer that raised nothing itself.

    That answer passed the controller as it was, so its shortened form takes nothing
    more on trust, and the rewrite asks for no reading. One that raised something
    may not come back clean without a read.
    """

    if material.rejected_response is None:
        return False
    try:
        handed_back = json.loads(material.rejected_response)
    except json.JSONDecodeError:
        return False
    return isinstance(handed_back, dict) and is_clean_result(handed_back)


def is_clean_result(payload: "dict[str, Any]") -> bool:
    """Return whether an answer raises nothing for anyone to check.

    A finding is validated against the workspace and judged by a verifier, and a
    confirmed candidate has been both. An answer with neither is taken on trust,
    whatever its verdict says: an approval, a sound design, consistent
    documentation, a withholding that rests only on a prior comment, or a
    verification that confirms nothing. Decided by what the answer carries rather
    than by each level's verdict words, so a level or verdict added later is
    covered without a change here.
    """

    findings = payload.get("findings")
    if isinstance(findings, list) and findings:
        return False
    judgments = payload.get("judgments")
    if isinstance(judgments, list) and any(
        isinstance(judgment, dict) and judgment.get("verdict") == "confirmed"
        for judgment in judgments
    ):
        return False
    return True


class CodexEngine:
    """Translate the common review contract to Codex CLI arguments."""

    def __init__(self, settings: Settings):
        self.settings = settings
        # Read once per engine: the version of a CLI does not change mid-run.
        self._version_checked = False

    def _require_permission_profiles(self, timeout_seconds: int) -> None:
        """Refuse a Codex too old to confine itself to the workspace.

        An older Codex ignores the permission profile it is given and runs with its
        default sandbox, which reads the whole disk, so it is refused rather than
        trusted with the home folder.
        """

        if self._version_checked:
            return
        try:
            output = run_cmd(
                [*self.settings.review_engine_command, "--version"],
                timeout_seconds=timeout_seconds,
                environment=build_engine_environment(self.settings),
                inherit_environment=False,
            )
        except CommandError as error:
            raise EngineError(f"Could not read the Codex version: {error}") from error
        match = CODEX_VERSION_PATTERN.search(output)
        found = tuple(int(part) for part in match.groups()) if match else None
        if found is None or found < MIN_CODEX_VERSION:
            minimum = ".".join(str(part) for part in MIN_CODEX_VERSION)
            raise EngineError(
                f"Codex {minimum} or later is needed to keep a review inside its "
                f"workspace; found {match.group(0) if match else 'no version'}. "
                "Update Codex"
            )
        self._version_checked = True

    def review(
        self,
        repository: Repository,
        pull_request: PullRequest,
        material: ReviewMaterial,
        timeout_seconds: Optional[int] = None,
    ) -> Any:
        timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self.settings.review_timeout_seconds
        )
        if repository.path is None:
            raise EngineError(
                f"Repository {repository.slug} needs a local path for review"
            )
        if not repository.path.is_dir():
            raise EngineError(
                f"Configured repository path does not exist: {repository.path}"
            )
        # The check is part of this invocation, so its time comes out of the same
        # budget, and a fallback starts when the budget says it should.
        started = time.monotonic()
        self._require_permission_profiles(min(VERSION_TIMEOUT_SECONDS, timeout))
        timeout = max(1, timeout - int(time.monotonic() - started))

        schema = strict_output_schema(
            build_schema(self.settings.max_findings, material)
        )
        # The injection screen answers from its prompt alone, so it is neither told
        # how to read the workspace nor refused for not reading it.
        reading = reads_workspace(material)
        prompt = build_prompt(
            repository,
            pull_request,
            material,
            self.settings.max_findings,
        ) + (CODEX_READING_NOTE if reading else "")
        with tempfile.TemporaryDirectory(prefix="prwarden-codex-") as scratch:
            schema_path = Path(scratch) / "schema.json"
            answer_path = Path(scratch) / "answer.json"
            schema_path.write_text(
                json.dumps(schema, separators=(",", ":")), encoding="utf-8"
            )
            args = [
                *self.settings.review_engine_command,
                "exec",
                "--ephemeral",
                *codex_permission_arguments(material),
                "--color",
                "never",
                # The user configuration is also where Codex records trusted
                # projects, and a project it trusts has its `.codex/config.toml`
                # loaded: MCP servers, hooks, and a sandbox mode the reviewed head
                # would choose. A trusted parent directory covers every review
                # worktree beneath it, so the user configuration is not read at all.
                "--ignore-user-config",
                "--ignore-rules",
                "--config",
                "project_doc_max_bytes=0",
                "--output-schema",
                str(schema_path),
                # Events on standard output say which commands ran, the only
                # evidence of what Codex read; the answer goes to its own file.
                "--json",
                "--output-last-message",
                str(answer_path),
            ]
            if self.settings.review_model:
                args.extend(["--model", self.settings.review_model])
            effort = effort_for(self.settings, material)
            if effort:
                # `codex exec` has no effort flag: the level is a setting, and the
                # user configuration that would hold it is skipped above, so
                # without this override every role ran at the model's own default.
                # The level was validated against EFFORT_LEVELS at startup, and
                # quoting it keeps it a TOML string.
                args.extend(["--config", f'model_reasoning_effort="{effort}"'])
            args.append("-")

            try:
                output = run_cmd(
                    args,
                    cwd=repository.path,
                    input_text=prompt,
                    timeout_seconds=timeout,
                    environment=build_engine_environment(self.settings),
                    inherit_environment=False,
                )
            except CommandError as error:
                raise EngineError(_failure_detail(error, prompt)) from error
            events = _events(output)
            answer = (
                answer_path.read_text(encoding="utf-8")
                if answer_path.is_file()
                else ""
            )
        refuse_outside_reads(
            "Codex",
            outside_reads(
                reached_paths(events, os.path.expanduser("~")),
                repository.path,
                dependency_read_targets(material),
            ),
        )
        if not answer.strip():
            answer = _last_message(events)
        if not answer.strip():
            raise EngineError("Codex returned no answer")
        try:
            payload = json.loads(answer)
        except json.JSONDecodeError as error:
            raise EngineError(f"Codex returned invalid JSON: {error}") from error
        if not isinstance(payload, dict):
            raise EngineError("Codex returned an unexpected response")
        payload = without_nulls(payload)
        if (
            reading
            and is_clean_result(payload)
            and not workspace_reads(events)
            and not _shortens_a_clean_answer(material)
        ):
            # Nothing checks an answer that raises nothing, so one Codex gave
            # without reading a file would approve, settle a level, or discard the
            # candidates it was asked to verify, on the diff alone.
            raise EngineError(
                "Codex gave a clean result without reading the workspace: no "
                "command it ran succeeded, and a command is its only way to read "
                "a file"
            )
        return payload
