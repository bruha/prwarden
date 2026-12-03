"""What started this process: a coding agent, or something else.

A live run approves and comments as the reviewer, which is the operator's decision.
A coding agent working on one of the reviewed projects once started one itself,
setting `AUTO_REVIEW_DRY_RUN=0` beside `--live` to get past the dry-run default, so
a live run an agent starts is refused. So is a dry run: agents ran dry reviews of
their own pull requests, spending the operator's credits on heads the scheduled run
then reviewed again. An agent is recognised by the variable it
sets in the commands it runs, or by its executable among this process's ancestors.
An agent whose operator approved its run still may not move or bypass the record
of what was posted, which `STATE_OVERRIDE_FLAGS` explains.
Neither is proof against an agent that hides itself, so this stops an agent acting
on its own initiative, not one set on getting around it.
"""

import os
import subprocess
from typing import Mapping, Optional

# What an agent CLI sets in the environment of the commands it runs. Checked in
# order: a sandbox marker is the more specific one.
AGENT_VARIABLES = (
    ("CODEX_SANDBOX", "Codex, inside its sandbox"),
    ("CODEX_THREAD_ID", "Codex"),
    ("CLAUDECODE", "Claude Code"),
    # A KiroCrew agent, which runs its commands from its own node and Python
    # processes, so no agent CLI is among their ancestors.
    ("KIROCREW_SPAWNED", "KiroCrew"),
    ("KIRO_CHAT_CLI_BIN", "Kiro"),
)
# An agent CLI's executable, found among the ancestors when its variables were
# cleared, as `env -i` clears them.
AGENT_EXECUTABLES = {
    "codex": "Codex",
    "claude": "Claude Code",
    "kiro-cli": "Kiro",
    "kiro-cli-chat": "Kiro",
    "cursor-agent": "Cursor",
    "gemini": "Gemini CLI",
    "agy": "Antigravity",
    "opencode": "OpenCode",
    "aider": "Aider",
}
# Far enough to pass the shells an agent runs a command through, and bounded, since
# each step is one `ps` call.
MAX_ANCESTORS = 12


def _process(pid: int) -> "Optional[tuple[int, str]]":
    """Return a process's parent ID and executable name, or None when unknown."""

    try:
        output = subprocess.run(
            ["ps", "-o", "ppid=,comm=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    parent, _, command = output.partition(" ")
    try:
        return int(parent), os.path.basename(command.strip())
    except ValueError:
        return None


def started_by_agent() -> Optional[str]:
    """Return the coding agent that started this process, or None."""

    for name, agent in AGENT_VARIABLES:
        if os.environ.get(name):
            return agent
    pid = os.getppid()
    for _ in range(MAX_ANCESTORS):
        if pid <= 1:
            return None
        found = _process(pid)
        if found is None:
            return None
        parent, executable = found
        agent = AGENT_EXECUTABLES.get(executable.casefold())
        if agent:
            return agent
        pid = parent
    return None


def describe_launcher() -> Optional[str]:
    """Return what started this process, for an error, or None when unknown.

    The agent when one did, otherwise the parent process's executable name.
    """

    agent = started_by_agent()
    if agent:
        return agent
    found = _process(os.getppid())
    return found[1] or None if found else None


# What a review run an agent starts may not change even when its operator approved
# the run: the record of what was already posted, and where the configuration and
# that record are read from. An approved agent ran live reviews with --force and its
# own --state-file, so PR Warden found no record of its earlier comment and posted
# the same LGTM on one head twice. The approval is for a review, not for those.
STATE_OVERRIDE_FLAGS = (
    ("force", "--force"),
    ("env_file", "--env-file"),
    ("repositories_file", "--repositories-file"),
    ("state_file", "--state-file"),
)
# The same locations named in the environment, which wins over `.env`.
STATE_OVERRIDE_VARIABLES = (
    "PRWARDEN_HOME",
    "REPOSITORIES_FILE",
    "REVIEWS_FILE",
    "STATE_FILE",
)


def agent_state_overrides(
    arguments: Mapping[str, object], environ: Mapping[str, str]
) -> "Optional[tuple[str, list[str]]]":
    """Return the agent and what it overrode, when an agent sets STATE_OVERRIDE_*.

    The flags and variables a run sets that STATE_OVERRIDE_* name, or None when it
    sets none or no agent started it. Unlike ``unapproved_agent``, the operator's
    approval changes nothing here. ``environ`` is the environment before `.env`
    filled it in, so the operator's own `.env` never counts as an override.
    """

    found = [flag for name, flag in STATE_OVERRIDE_FLAGS if arguments.get(name)]
    found.extend(
        name for name in STATE_OVERRIDE_VARIABLES if environ.get(name, "").strip()
    )
    if not found:
        return None
    agent = started_by_agent()
    return (agent, found) if agent else None


def unapproved_agent(operator_approved: bool) -> Optional[str]:
    """Return the agent that started this process, unless its operator approved.

    The one check every way of reviewing or turning on live delivery makes: a review
    run, dry or live, a schedule that runs live, and setup's switch to live. Each
    refuses with its own words when this names an agent, and none of them names the
    override, which is the operator's.
    """

    return None if operator_approved else started_by_agent()
