"""`prwarden status`: what PR Warden decided on one pull request, why, and what its
next run will do with it.

Reads this host's review state and history, and asks GitHub about the pull request
as it is now. It writes nothing and calls no model, so it costs no credits, and a
coding agent may run it. Every text it prints from the pull request, the state, or
the history is untrusted data and is printed with control characters replaced.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from . import github
from .cli import _destination
from .commands import CommandError
from .config import ConfigError, Settings, load_settings
from .history import (
    EXISTING_REVIEW_RECEIPT,
    HISTORY_DIRECTORY_NAME,
    OWN_GITHUB_DESTINATION,
    SLACK_DESTINATION,
    HistoryError,
    annotated,
    entry_lines,
    local_moment,
    printable,
    read_entries,
    select,
)
from .models import PullRequest, PullRequestSnapshot, Repository
from .review import blocking_checks, failed_checks
from .state import JsonStateStore, StateError

SCHEMA_VERSION = 1
HEAD_WIDTH = 12
# What a state record says about a decision, as this command reports it.
RECORDED_FIELDS = (
    "status",
    "updated_at",
    "reason",
    "error",
    "receipt_id",
    "failed_checks",
    "policy_changes",
    "unread_paths",
    "outside_author",
    "blocking_comment_ids",
)


def _items(record: "Mapping[str, Any]", name: str) -> "tuple[str, ...]":
    value = record.get(name)
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)


def _listed(items: "Sequence[str]") -> str:
    return ", ".join(printable(item) for item in items)


def _route(destination: str, account: str) -> str:
    """Say where this pull request's review goes, and why there."""

    if destination == SLACK_DESTINATION:
        return (
            f"Slack, not GitHub: {account} opened it, and this repository sends "
            "the reviewer's own pull requests to Slack"
        )
    if destination == OWN_GITHUB_DESTINATION:
        return (
            f"GitHub, as {account}, with findings or an LGTM comment: {account} "
            "opened it, and nobody approves their own pull request"
        )
    return f"GitHub, as {account}, with findings or an approval"


def _required_failures(
    repository: Repository, pull_request: PullRequest
) -> "tuple[str, ...]":
    """Return the failed checks that hold an approval at this head now."""

    failing = failed_checks(github.list_pull_request_checks(repository, pull_request))
    if not failing:
        return ()
    try:
        required = github.check_requirements(repository, pull_request)
    except CommandError:
        # As a run does: an answer that cannot be read lets every failed check hold.
        required = None
    return blocking_checks(failing, required)


def next_run(
    settings: Settings,
    repository: Repository,
    pull_request: PullRequest,
    snapshot: PullRequestSnapshot,
    merged: bool,
    destination: str,
    record: "Optional[Mapping[str, Any]]",
) -> str:
    """Say what the next run will do with this pull request, and what changes that.

    Follows the order a run decides in: whether it lists the pull request at all,
    then what its record at this head settles. Read from the record a run would
    read, with the checks read again, since a check that passes reopens a head.
    """

    if merged:
        return "Nothing: the pull request is merged."
    if snapshot.state != "open":
        return "Nothing: the pull request is closed."
    if snapshot.is_draft:
        return "Nothing while it is a draft; it is reviewed once it is ready."
    excluded = {label.strip().casefold() for label in settings.excluded_pr_labels}
    held_by = sorted(snapshot.labels.intersection(excluded))
    if held_by:
        return f"Nothing while it has the excluded label {_listed(held_by)}."
    if record is None:
        account = github.reviewer_account(repository, settings.reviewer_username)
        if destination == "github" and github.has_current_review(
            repository, pull_request, account
        ):
            return (
                f"Skips this head: it already has a review from {account}. A new "
                "push is reviewed."
            )
        return "Reviews this head."
    status = record.get("status")
    if status == "delivered":
        if record.get("receipt_id") == EXISTING_REVIEW_RECEIPT:
            return (
                "Skips this head: it already had a review on GitHub. A new push is "
                "reviewed."
            )
        return (
            "Skips this head: its review was delivered. A new push is reviewed, and "
            "resolving every finding it posted reopens the approval."
        )
    if status == "approval_withheld":
        return _after_withheld(repository, pull_request, record)
    if status == "merge_conflict":
        return (
            "Checks whether the conflict is gone once either branch moves, and "
            "reviews this head again when it is."
        )
    if status == "delivery_uncertain":
        return (
            "Skips this head: its delivery may have reached GitHub or Slack, so it "
            "is never sent again. Check the pull request; --force reviews it again."
        )
    if status == "delivery_blocked":
        return (
            "Skips this head: what it would have posted held a credential, so "
            "nothing was posted. A new push or --force reviews it again."
        )
    if status in ("skipped_oversized", "oversized_notified", "oversized_not_notified"):
        return (
            "Skips this head: it is too large to review whole, and a person was "
            "asked to review it. A new push is reviewed."
        )
    if status == "no_findings":
        return "Skips this head: its review found nothing. A new push is reviewed."
    if status == "failed":
        error = printable(record.get("error") or "")
        return "Reviews this head again; the last review failed" + (
            f": {error}" if error else "."
        )
    return (
        "Reviews this head again; the last review ended at "
        f"{printable(status or 'an unknown state')}."
    )


def _after_withheld(
    repository: Repository,
    pull_request: PullRequest,
    record: "Mapping[str, Any]",
) -> str:
    """Say what reopens a head whose approval was withheld, in a run's order."""

    if _items(record, "blocking_comment_ids"):
        return (
            "Stays withheld while the review comments it was withheld over are "
            "unresolved and unchanged; resolving or answering them reopens it, as "
            "does a new push."
        )
    policy = _items(record, "policy_changes")
    if policy:
        return (
            "Waits for a person with write access, other than its author, to "
            "approve this head or comment LGTM: it changes review policy "
            f"({_listed(policy)}). A new push is reviewed."
        )
    if record.get("outside_author") is True:
        return (
            "Stays withheld: a person outside this public repository opened it, so "
            "a maintainer approves it. A new push or --force reviews it again."
        )
    unread = _items(record, "unread_paths")
    if unread:
        return (
            f"Stays withheld while {_listed(unread)} cannot be read; a new push, an "
            "ignore pattern, a larger max_diff_bytes, or --force reopens it."
        )
    if _items(record, "failed_checks"):
        try:
            holding = _required_failures(repository, pull_request)
        except CommandError as error:
            return (
                "Stays withheld until its failed checks pass; they could not be "
                f"read now: {printable(error)}"
            )
        if holding:
            word = "check" if len(holding) == 1 else "checks"
            return (
                f"Waits for {word} {_listed(holding)} to pass; a re-run that passes "
                "or a new push reopens it."
            )
        return "Reviews this head again: the checks that held it no longer fail."
    return "Reviews this head again: its record names nothing that keeps it withheld."


def build_report(
    settings: Settings,
    repository: Repository,
    pull_request: PullRequest,
    snapshot: PullRequestSnapshot,
    merged: bool,
    records: "Mapping[str, Mapping[str, Any]]",
    entries: "Sequence[Mapping[str, Any]]",
) -> "dict[str, Any]":
    """Return everything this command reports, as its JSON prints it."""

    destination = _destination(repository, pull_request, settings.reviewer_username)
    account = github.reviewer_account(repository, settings.reviewer_username)
    head = snapshot.head_sha
    record = records.get(
        JsonStateStore.key(repository.slug, pull_request.number, head, destination)
    )
    at_head = [entry for entry in entries if entry.get("head") == head]
    latest = (at_head or list(entries) or [None])[-1]
    excluded = {label.strip().casefold() for label in settings.excluded_pr_labels}
    earlier_heads = {
        key.split("#")[2]
        for key in records
        if key.count("#") == 3 and key.split("#")[2] != head
    }
    return {
        "schema": SCHEMA_VERSION,
        "repository": repository.slug,
        "pull_request": pull_request.number,
        "title": pull_request.title,
        "url": pull_request.url,
        "author": pull_request.author,
        "state": "merged" if merged else snapshot.state,
        "draft": snapshot.is_draft,
        "excluded_labels": sorted(snapshot.labels.intersection(excluded)),
        "head": head,
        "destination": destination,
        "route": _route(destination, account),
        "outside_contributor": destination == "github"
        and github.outside_contributor(snapshot),
        "recorded": (
            None
            if record is None
            else {
                name: record[name]
                for name in RECORDED_FIELDS
                if record.get(name) not in (None, "", [], False)
            }
        ),
        "next_run": next_run(
            settings, repository, pull_request, snapshot, merged, destination, record
        ),
        "earlier_heads": len(earlier_heads),
        "reviews_recorded": len(entries),
        "latest_review": None if latest is None else annotated(latest),
        "latest_review_is_of_this_head": bool(at_head),
    }


def render(report: "Mapping[str, Any]") -> "list[str]":
    """Return the report as lines for a person."""

    state = report["state"] + (", draft" if report["draft"] else "")
    if report["excluded_labels"]:
        state += ", excluded label " + _listed(report["excluded_labels"])
    lines = [
        f"{printable(report['repository'])} #{report['pull_request']}  "
        f"{printable(report['title'])}",
        printable(report["url"]),
        f"Now:      {state}, head {printable(report['head'])[:HEAD_WIDTH]}, by "
        f"@{printable(report['author'])}",
        f"Route:    {printable(report['route'])}",
    ]
    if report["outside_contributor"]:
        lines.append(
            "          a person outside this public repository opened it, so a "
            "maintainer approves it"
        )
    recorded = report["recorded"]
    if recorded is None:
        lines.append("Recorded: no live review of this head")
    else:
        text = printable(str(recorded.get("status", "")).replace("_", " "))
        reason = recorded.get("reason") or recorded.get("error")
        if reason:
            text += f": {printable(reason)}"
        lines.append(f"Recorded: {text}")
        when = recorded.get("updated_at")
        if when:
            lines.append(f"          at {local_moment(when) or printable(when)}")
    lines.append(f"Next run: {report['next_run']}")
    if report["earlier_heads"]:
        count = report["earlier_heads"]
        lines.append(
            f"          {count} earlier head{'s' if count != 1 else ''} recorded; "
            "prwarden history --repo "
            f"{printable(report['repository'])} --pr {report['pull_request']} "
            "lists every review"
        )
    latest = report["latest_review"]
    if latest is not None:
        lines.append("")
        lines.append(
            "Last review of this head:"
            if report["latest_review_is_of_this_head"]
            else "Last review recorded, of an earlier head:"
        )
        lines.extend(entry_lines(latest))
    return lines


def _configured(settings: Settings, name: str) -> Repository:
    wanted = name.casefold()
    for repository in settings.repositories:
        if wanted in (repository.slug.casefold(), repository.name.casefold()):
            return repository
    raise ConfigError(f"No configured repository is named {name}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prwarden status",
        description=(
            "Explain what PR Warden decided on one pull request, why, and what its "
            "next run will do. Reads GitHub and this host's records only: no "
            "GitHub write, no model."
        ),
    )
    parser.add_argument(
        "--repo", required=True, help="repository name or owner/repository slug"
    )
    parser.add_argument("--pr", type=int, required=True, help="pull request number")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--env-file", type=Path, help="dotenv file to load")
    parser.add_argument(
        "--state-file",
        type=Path,
        help="read this state file and the history beside it; overrides STATE_FILE",
    )
    return parser


def main(argv: Sequence[str], print_line: Callable[[str], None] = print) -> int:
    """Print the report; exit 1 when GitHub or part of the history was unreadable."""

    args = build_parser().parse_args(argv)
    try:
        settings = load_settings(args.env_file, state_file=args.state_file)
        repository = _configured(settings, args.repo)
        github.pin_github_account(settings.reviewer_username, settings.repositories)
        with JsonStateStore(settings.state_file, lock_enabled=False) as store:
            records = store.pull_request_records(repository.slug, args.pr)
        entries, unreadable = read_entries(
            settings.state_file.parent / HISTORY_DIRECTORY_NAME
        )
    except (ConfigError, StateError, HistoryError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    except CommandError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    matching = select(entries, repository=repository.slug, number=args.pr)
    try:
        pull_request, snapshot, merged = github.read_pull_request(
            repository, args.pr
        )
        report = build_report(
            settings, repository, pull_request, snapshot, merged, records, matching
        )
    except CommandError as error:
        # Never a guess: without GitHub's answer the next run cannot be told.
        print(
            f"ERROR: could not read {repository.slug}#{args.pr} on GitHub: {error}; "
            "prwarden history shows what this host recorded",
            file=sys.stderr,
        )
        return 1
    if args.json:
        print_line(json.dumps(report, indent=2, sort_keys=True))
    else:
        for line in render(report):
            print_line(line)
    if unreadable:
        print(
            f"Note: {unreadable} history line{'s' if unreadable != 1 else ''} could "
            "not be read and are left out",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
