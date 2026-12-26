"""Workflow changes that only move pinned actions to releases checked on GitHub.

A change under `.github/workflows/` is review policy: it can rewrite what CI checks,
or hand the workflow's token to new code, so PR Warden approves one only once a
person has signed it off. Dependabot's bump of an action pinned by commit is the one
workflow change the controller checks on its own, with no model, and it holds only
when all of these do:

1. Dependabot opened the pull request, as GitHub names its author and says it is a
   bot, a login no person can hold.
2. Every changed line of the file is a `uses:` line that keeps its action and
   changes only the pinned commit and its `# version` comment.
3. The new commit is the one that tag points to in the action's own repository, so
   a commit that exists only in a fork, which GitHub also resolves, is refused.
4. The new commit descends from the old one, so the bump is no downgrade.
5. GitHub first recorded the new commit in that repository at least seven days
   ago, by the earliest check suite it holds for it, a time the pusher cannot set.
   A commit GitHub holds no check suite for is held.

None of this says the release is safe, only that it is the release it names and is
not new. The wait is what stands against a tag moved to new code, as in the March
2025 attack on `tj-actions/changed-files`, which such a moved tag would otherwise
carry into an approval.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional, Sequence

from .commands import CommandError
from .github import action_tag_commit, commit_comparison, earliest_check_suite
from .models import Repository

# Dependabot as `gh pr list` and as the REST API name it. A person's login cannot
# hold a slash or brackets, so neither can be taken by an account.
DEPENDABOT_AUTHORS = frozenset(("app/dependabot", "dependabot[bot]"))
WORKFLOW_DIRECTORY = ".github/workflows/"
MIN_RELEASE_AGE = timedelta(days=7)

# One pinned `uses:` line: an action of a repository on GitHub, the full commit it
# is pinned to, and the version Dependabot writes beside it. A quoted value, a local
# or Docker action, a branch or tag in place of a commit, or a version with a slash
# is not read as one, so it is held.
_USES = re.compile(
    r"(?P<lead>[ \t]*(?:-[ \t]+)?)uses:[ \t]+"
    r"(?P<action>(?P<repository>[A-Za-z0-9][A-Za-z0-9-]*/"
    r"[A-Za-z0-9_][A-Za-z0-9._-]*)(?:/[A-Za-z0-9_][A-Za-z0-9._-]*)*)"
    r"@(?P<commit>[0-9a-f]{40})[ \t]+#[ \t]+"
    r"(?P<version>[A-Za-z0-9][A-Za-z0-9._+-]*)[ \t]*"
)


@dataclass(frozen=True)
class ActionBump:
    """One pinned action moved from one commit to another."""

    action: str
    repository: str
    old_commit: str
    new_commit: str
    version: str


def parse_bumps(patch: str) -> "Optional[tuple[ActionBump, ...]]":
    """Return the bumps a file's patch makes, or None when it changes anything else.

    Each hunk's removed lines pair in order with its added lines, and each pair must
    be the same `uses:` line of the same action, indented alike, with only its
    commit and version changed.
    """

    bumps: "list[ActionBump]" = []
    for hunk in re.split(r"^@@[^\n]*@@[^\n]*\n?", patch, flags=re.MULTILINE)[1:]:
        removed: "list[str]" = []
        added: "list[str]" = []
        for line in hunk.splitlines():
            if line.startswith("-"):
                removed.append(line[1:])
            elif line.startswith("+"):
                added.append(line[1:])
        if len(removed) != len(added):
            return None
        for old_line, new_line in zip(removed, added):
            old, new = _USES.fullmatch(old_line), _USES.fullmatch(new_line)
            if (
                old is None
                or new is None
                or old.group("lead") != new.group("lead")
                or old.group("action") != new.group("action")
            ):
                return None
            bumps.append(
                ActionBump(
                    action=new.group("action"),
                    repository=new.group("repository"),
                    old_commit=old.group("commit"),
                    new_commit=new.group("commit"),
                    version=new.group("version"),
                )
            )
    return tuple(bumps) or None


def bump_doubt(
    repository: Repository, bump: ActionBump, now: datetime
) -> Optional[str]:
    """Return why a bump is not the named, older release, or None when it is.

    Any answer GitHub cannot give is a doubt, so not knowing never lifts the hold.
    """

    new, old = bump.new_commit[:12], bump.old_commit[:12]
    try:
        tagged = action_tag_commit(repository, bump.repository, bump.version)
        if tagged != bump.new_commit:
            return (
                f"{bump.repository} tag {bump.version} names {tagged[:12]}, not the "
                f"pinned {new}"
            )
        status = commit_comparison(
            repository, bump.repository, bump.old_commit, bump.new_commit
        )
        if status != "ahead":
            return f"{new} is {status} of {old} in {bump.repository}, not ahead of it"
        first_seen = earliest_check_suite(repository, bump.repository, bump.new_commit)
    except CommandError as error:
        return f"could not check {bump.repository} {bump.version}: {error}"
    if first_seen is None:
        return (
            f"GitHub holds no check suite for {new} in {bump.repository}, so nothing "
            "says when it was pushed"
        )
    age = now - first_seen
    if age < MIN_RELEASE_AGE:
        days = max(0, int(age.total_seconds() // 86400))
        return (
            f"GitHub first recorded {new} in {bump.repository} {days} "
            f"day{'s' if days != 1 else ''} ago, under the "
            f"{MIN_RELEASE_AGE.days} days a release must wait"
        )
    return None


def verified_workflow_bumps(
    repository: Repository,
    author: str,
    author_is_bot: bool,
    files: "Sequence[Mapping[str, Any]]",
    now: Optional[datetime] = None,
) -> "tuple[dict[str, str], dict[str, str]]":
    """Return the workflow files whose change is only verified bumps, and the rest.

    The first maps each such file to what it moves; the second, each other changed
    workflow file of a Dependabot pull request to why it still needs a sign-off.
    A pull request anyone else opened is not checked at all.
    """

    if author not in DEPENDABOT_AUTHORS or not author_is_bot:
        return {}, {}
    moment = now or datetime.now(timezone.utc)
    verified: "dict[str, str]" = {}
    held: "dict[str, str]" = {}
    for file_data in files:
        path = file_data.get("filename")
        if not isinstance(path, str) or not path.startswith(WORKFLOW_DIRECTORY):
            continue
        patch = file_data.get("patch")
        if (
            file_data.get("status") != "modified"
            or file_data.get("previous_filename")
            or not isinstance(patch, str)
        ):
            held[path] = "it is not a modified file with a patch GitHub listed"
            continue
        bumps = parse_bumps(patch)
        if bumps is None:
            held[path] = "it changes more than the commits pinned actions run"
            continue
        doubts = [
            doubt
            for doubt in (bump_doubt(repository, bump, moment) for bump in bumps)
            if doubt is not None
        ]
        if doubts:
            held[path] = "; ".join(doubts)
            continue
        verified[path] = "moves " + ", ".join(
            f"{bump.action} to {bump.version}" for bump in bumps
        )
    return verified, held
