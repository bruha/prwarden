"""`prwarden audit`: whether what the reviewer posted on GitHub is what PR Warden
recorded posting.

PR Warden posts as an account a person, another tool, or an agent can post as too.
An agent once ran live reviews with its own state file, so the same LGTM reached
one head twice and nothing on this host recorded the second. The audit reads what
the account posted on each configured repository and compares it with the state
file and the review history:

- a post that carries PR Warden's marker, or an approval by the reviewer, with no
  record of it here;
- two approvals of one commit, two LGTM comments for one head, or two design notes
  on one pull request;
- a post recorded here that GitHub no longer has;
- a delivery recorded as uncertain, and whether it did post.

It only reads: no GitHub write, no model. A repository read as its own account
(`github_account`) is a person's account, whose own approvals are theirs, so only
posts carrying PR Warden's marker count there. A live run that reviews every
repository audits once a day, and says what it found in Slack, never naming a
repository kept out of Slack.
"""

import argparse
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from . import github
from .commands import CommandError
from .config import ConfigError, Settings, load_settings
from .delivery import DeliveryError, DeliveryUncertainError, send_slack_message
from .history import HISTORY_DIRECTORY_NAME, HistoryError, read_entries
from .models import Repository
from .state import JsonStateStore, StateError

AUDIT_FILE_NAME = "audit.json"
DEFAULT_HOURS = 24
# A live run audits a repository again once this long has passed since its last
# audit, so the first run of each working day does it whichever slot that is.
DAILY_HOURS = 20
# However long since the last audit, one reads at most this far back.
MAX_DAYS = 7
# An uncertain delivery is matched to a post GitHub created this close before the
# record of it, which is written once the write has failed or timed out.
UNCERTAIN_BEFORE = timedelta(minutes=15)
UNCERTAIN_AFTER = timedelta(minutes=5)
# A Slack message names at most this many items, each cut to this length, and says
# how many more there were.
MAX_SLACK_ITEMS = 15
MAX_SLACK_ITEM_CHARACTERS = 300

UNRECORDED = "unrecorded"
DUPLICATE = "duplicate"
MISSING = "missing"
UNCERTAIN_POSTED = "uncertain_posted"
UNCERTAIN_NOT_POSTED = "uncertain_not_posted"
UNCERTAIN_UNKNOWN = "uncertain_unknown"

DELIVERED = "delivered"
UNCERTAIN = "delivery_uncertain"
GITHUB_DESTINATIONS = ("github", "github-own")
# What each level of a history entry posted.
LEVEL_POSTS = {
    "code": "code review",
    "design": "design notes",
    "docs": "documentation notes",
}
# The head a comment names, as the LGTM and waiting comments write it.
NAMED_HEAD = re.compile(r"`([0-9a-f]{12})`")


@dataclass(frozen=True)
class Recorded:
    """One GitHub post this host recorded making, or may have made."""

    repository: str
    number: int
    # None for an uncertain delivery: its write gave back no ID.
    receipt: Optional[str]
    what: str
    status: str
    updated_at: Optional[datetime]
    # Whether the receipt is a review's, a conversation comment's, or either.
    review: Optional[bool]
    # The head a head record is for; None for a pull-request record.
    head: Optional[str] = None
    destination: str = "github"


@dataclass(frozen=True)
class Discrepancy:
    repository: str
    number: int
    kind: str
    text: str
    url: Optional[str] = None


@dataclass(frozen=True)
class AuditResult:
    since: datetime
    discrepancies: "tuple[Discrepancy, ...]"
    # A repository whose posts could not be read, as `slug: reason`.
    errors: "tuple[str, ...]"
    # A repository with more recently updated pull requests than one audit reads.
    truncated: "tuple[str, ...]"
    # The repositories read whole, whose window may move on.
    read: "tuple[str, ...]" = ()
    # History lines that could not be read, whose receipts are unknown.
    unreadable_history: int = 0

    @property
    def complete(self) -> bool:
        return not (self.errors or self.truncated or self.unreadable_history)


def _time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _receipt(value: Any) -> Optional[str]:
    text = str(value) if isinstance(value, (str, int)) else ""
    return text if text.isdigit() else None


def _recorded(status: Any, receipt: Optional[str]) -> bool:
    """Return whether a record says a post was made, or may have been."""

    return (status == DELIVERED and receipt is not None) or status == UNCERTAIN


def _from_state(key: str, record: Mapping[str, Any]) -> Optional[Recorded]:
    parts = key.split("#")
    receipt = _receipt(record.get("receipt_id"))
    status = record.get("status")
    if not _recorded(status, receipt) or len(parts) not in (3, 4):
        return None
    if not parts[1].isdigit():
        return None
    destination = parts[-1]
    head: Optional[str] = None
    base = "github"
    if len(parts) == 3:
        if destination not in ("design", "docs"):
            return None
        what = LEVEL_POSTS[destination]
        review: Optional[bool] = False
    else:
        head = parts[2]
        base, _, suffix = destination.partition(":")
        if base not in GITHUB_DESTINATIONS:
            return None
        if suffix:
            what = "reminder" if suffix == "reminder" else "waiting note"
            review = bool(record.get("inline"))
        else:
            what = "code review"
            review = True if base == "github" else None
    return Recorded(
        parts[0].casefold(),
        int(parts[1]),
        receipt,
        what,
        str(status),
        _time(record.get("updated_at")),
        review,
        head,
        base,
    )


def _from_history(entry: Mapping[str, Any]) -> "list[Recorded]":
    destination = entry.get("destination")
    if destination not in GITHUB_DESTINATIONS:
        return []
    found = []
    for level in LEVEL_POSTS:
        data = entry.get(level)
        if not isinstance(data, Mapping):
            continue
        receipt = _receipt(data.get("receipt"))
        if not _recorded(data.get("status"), receipt):
            continue
        review: Optional[bool] = False
        if level == "code":
            review = True if destination == "github" else None
        head = entry.get("head") if level == "code" else None
        found.append(
            Recorded(
                str(entry.get("repository", "")).casefold(),
                int(entry.get("pull_request", 0)),
                receipt,
                LEVEL_POSTS[level],
                str(data.get("status")),
                _time(entry.get("recorded_at")),
                review,
                head if isinstance(head, str) else None,
                str(destination),
            )
        )
    return found


def recorded_posts(
    records: Mapping[str, Any], entries: "Sequence[Mapping[str, Any]]"
) -> "list[Recorded]":
    """Return every GitHub post the state file and the history record.

    Both, because the state keeps one receipt per key and the documentation level
    can post again under the same key, which the history of each run still holds.
    """

    candidates = [
        _from_state(key, record)
        for key, record in records.items()
        if isinstance(record, Mapping)
    ]
    for entry in entries:
        candidates.extend(_from_history(entry))
    # One post once, the state's record of it first: it has the latest status.
    found: "dict[tuple[Any, ...], Recorded]" = {}
    for recorded in candidates:
        if recorded is None:
            continue
        identity = (recorded.repository, recorded.number) + (
            (recorded.receipt,)
            if recorded.receipt is not None
            else (recorded.what, recorded.head, recorded.destination)
        )
        found.setdefault(identity, recorded)
    return list(found.values())


def _review_kind(review: Mapping[str, Any], person: bool) -> Optional[str]:
    body = str(review.get("body") or "")
    if github.carries_marker(body, github.WAITING_COMMENT_MARKER):
        return "waiting note"
    if review.get("marked"):
        return "review with findings"
    if review.get("state") == "APPROVED":
        signed = github.carries_marker(body, github.APPROVAL_COMMENT_MARKER)
        # A person's own approvals are theirs, and a plain approval has no marker.
        return "approval" if signed or not person else None
    return None


def _comment_kind(body: str) -> Optional[str]:
    for marker, kind in (
        (github.LGTM_COMMENT_MARKER, "LGTM"),
        (github.DESIGN_COMMENT_MARKER, "design notes"),
        (github.DOCS_COMMENT_MARKER, "documentation notes"),
        (github.WAITING_COMMENT_MARKER, "waiting note"),
    ):
        if github.carries_marker(body, marker):
            return kind
    return "PR Warden comment" if github.carries_any_marker(body) else None


def _when(value: Any) -> str:
    # A record's time is read into a datetime already, and a post's is GitHub's
    # text; either is said in UTC, which is what the label claims.
    moment = value if isinstance(value, datetime) else _time(value)
    if moment is None or moment.tzinfo is None:
        return "at an unknown time"
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _named_head(post: Mapping[str, Any]) -> Optional[str]:
    found = NAMED_HEAD.search(str(post.get("body") or ""))
    return found.group(1) if found else None


def _is_post_of(post: Mapping[str, Any], kind: str, record: Recorded) -> bool:
    """Return whether ``post`` is the one an uncertain ``record`` may have made."""

    if int(post["number"]) != record.number or record.updated_at is None:
        return False
    created = _time(post.get("created"))
    if created is None or not (
        record.updated_at - UNCERTAIN_BEFORE
        <= created
        <= record.updated_at + UNCERTAIN_AFTER
    ):
        return False
    head = record.head or ""
    on_head = post.get("commit") == head or (
        bool(head) and _named_head(post) == head[:12]
    )
    if record.what == "code review":
        kinds = ("approval", "review with findings")
        if record.destination == "github-own":
            kinds = ("LGTM", "review with findings")
        return kind in kinds and on_head
    if record.what in ("waiting note", "reminder"):
        return kind == "waiting note" and on_head
    return kind == record.what


def audit_repository(
    repository: Repository,
    account: str,
    posts: Mapping[str, Any],
    recorded: "Sequence[Recorded]",
    since: datetime,
    exists: "Callable[[Repository, int, str, Optional[bool]], bool]",
) -> "list[Discrepancy]":
    """Return what one repository's posts and records disagree about.

    ``recorded`` is this repository's records. ``exists`` asks GitHub about a
    delivered post the window's posts do not hold, and raises when it cannot tell.
    """

    slug = repository.slug
    person = bool(repository.github_account)
    found: "list[Discrepancy]" = []
    items = [
        (review, _review_kind(review, person)) for review in posts.get("reviews", ())
    ] + [
        (comment, _comment_kind(str(comment.get("body") or "")))
        for comment in posts.get("comments", ())
    ]
    marked = [(item, kind) for item, kind in items if kind is not None]
    posted = {(int(item["number"]), str(item["id"])) for item, _ in items}
    delivered = {
        (item.number, item.receipt) for item in recorded if item.receipt is not None
    }

    # Each uncertain delivery in the window, and the post it made if it made one,
    # which is then its record. A post another record already holds is not it.
    claimed: "set[tuple[int, str]]" = set()
    for record in recorded:
        if record.status != UNCERTAIN or record.updated_at is None:
            continue
        if record.updated_at < since:
            continue
        match = next(
            (
                item
                for item, kind in marked
                if (int(item["number"]), str(item["id"])) not in claimed | delivered
                and _is_post_of(item, kind, record)
            ),
            None,
        )
        if match is not None:
            claimed.add((int(match["number"]), str(match["id"])))
            kind, outcome = UNCERTAIN_POSTED, "did post"
        elif posts.get("truncated"):
            # Its post may be among those this audit did not read.
            kind = UNCERTAIN_UNKNOWN
            outcome = "may have posted: not every post was read"
        else:
            kind, outcome = UNCERTAIN_NOT_POSTED, "did not post"
        found.append(
            Discrepancy(
                slug,
                record.number,
                kind,
                f"{record.what} recorded as uncertain on {_when(record.updated_at)} "
                + outcome,
                match.get("url") if match is not None else None,
            )
        )

    known = delivered | claimed
    approvals: "dict[tuple[int, str], list[Mapping[str, Any]]]" = {}
    lgtms: "dict[tuple[int, str], list[Mapping[str, Any]]]" = {}
    designs: "dict[int, list[Mapping[str, Any]]]" = {}
    # Posts from before the window were read only to find an uncertain delivery's.
    for item, kind in marked:
        created = _time(item.get("created"))
        if created is not None and created < since:
            continue
        number = int(item["number"])
        if kind == "approval":
            approvals.setdefault((number, str(item.get("commit"))), []).append(item)
        elif kind == "LGTM":
            head = _named_head(item)
            if head:
                lgtms.setdefault((number, head), []).append(item)
        elif kind == "design notes":
            designs.setdefault(number, []).append(item)
        if (number, str(item["id"])) not in known:
            found.append(
                Discrepancy(
                    slug,
                    number,
                    UNRECORDED,
                    f"{kind} by {account} on {_when(item.get('created'))} that PR "
                    "Warden here has no record of: a run with other state, another "
                    "tool, or a person posted it",
                    item.get("url"),
                )
            )

    groups: "list[tuple[str, Sequence[Mapping[str, Any]]]]" = [
        (f"approvals of commit {commit[:12]}", same)
        for (_, commit), same in approvals.items()
    ]
    groups += [
        (f"LGTM comments for head {head}", same)
        for (_, head), same in lgtms.items()
    ]
    groups += [("design notes", same) for same in designs.values()]
    for subject, group in groups:
        if len(group) > 1:
            found.append(
                Discrepancy(
                    slug,
                    int(group[0]["number"]),
                    DUPLICATE,
                    f"{len(group)} {subject} by {account}",
                    group[-1].get("url"),
                )
            )

    for record in recorded:
        if record.status != DELIVERED or record.receipt is None:
            continue
        if record.updated_at is None or record.updated_at < since:
            continue
        if (record.number, record.receipt) in posted:
            continue
        if exists(repository, record.number, record.receipt, record.review):
            continue
        found.append(
            Discrepancy(
                slug,
                record.number,
                MISSING,
                f"{record.what} recorded as delivered ({record.receipt}) is no "
                "longer on GitHub",
            )
        )
    return found


def run_audit(
    settings: Settings,
    records: Mapping[str, Any],
    entries: "Sequence[Mapping[str, Any]]",
    windows: "Mapping[str, datetime]",
    repositories: "Optional[Sequence[Repository]]" = None,
    read: "Callable[..., Mapping[str, Any]]" = github.list_account_posts,
    exists: "Callable[[Repository, int, str, Optional[bool]], bool]" = (
        github.post_exists
    ),
    unreadable_history: int = 0,
) -> AuditResult:
    """Audit each repository's posts from where its window starts.

    ``windows`` maps a slug, folded to one case, to where its window starts; a
    repository it does not name is not audited. GitHub must be pinned.
    """

    recorded = recorded_posts(records, entries)
    discrepancies: "list[Discrepancy]" = []
    errors: "list[str]" = []
    truncated: "list[str]" = []
    read_whole: "list[str]" = []
    starts = []
    for repository in repositories or settings.repositories:
        slug = repository.slug.casefold()
        since = windows.get(slug)
        if since is None:
            continue
        starts.append(since)
        account = github.reviewer_account(repository, settings.reviewer_username)
        own = [item for item in recorded if item.repository == slug]
        try:
            # From before the window too, for a post an uncertain delivery made
            # just before its record of it.
            posts = read(repository, account, since - UNCERTAIN_BEFORE)
            discrepancies += audit_repository(
                repository, account, posts, own, since, exists
            )
        except CommandError as error:
            errors.append(f"{repository.slug}: {error}")
            continue
        if posts.get("truncated"):
            truncated.append(repository.slug)
        else:
            read_whole.append(slug)
    return AuditResult(
        min(starts) if starts else datetime.now(timezone.utc),
        tuple(discrepancies),
        tuple(errors),
        tuple(truncated),
        tuple(read_whole),
        unreadable_history,
    )


def _truncated_text(slug: str) -> str:
    return (
        f"{slug}: more was posted than one audit reads, over "
        f"{github.MAX_AUDITED_PULL_REQUESTS} pull requests updated or "
        f"{github.MAX_AUDITED_COMMENT_PAGES * 100} comments; the rest was not read"
    )


def _history_text(count: int) -> str:
    return (
        f"{count} line{'s' if count != 1 else ''} of the review history could not be "
        "read, so a post reported as having no record may be one this host made"
    )


def render(result: AuditResult, account: str) -> "list[str]":
    since = result.since.strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"Audit of what {account} posted since {since}:"]
    for item in result.discrepancies:
        link = f" {item.url}" if item.url else ""
        lines.append(f"  {item.repository}#{item.number}: {item.text}{link}")
    lines += [f"  {_truncated_text(slug)}" for slug in result.truncated]
    lines += [f"  could not read {error}" for error in result.errors]
    if result.unreadable_history:
        lines.append(f"  {_history_text(result.unreadable_history)}")
    if not result.discrepancies and result.complete:
        lines.append("  everything posted matches what PR Warden recorded")
    return lines


def _bounded(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= MAX_SLACK_ITEM_CHARACTERS:
        return flat
    return flat[: MAX_SLACK_ITEM_CHARACTERS - 1].rstrip() + "…"


def slack_message(
    result: AuditResult, account: str, repositories: "Sequence[Repository]"
) -> Optional[str]:
    """Return the Slack message for a result, or None when there is nothing to say.

    A repository kept out of Slack is counted, never named, and the message names
    at most MAX_SLACK_ITEMS items.
    """

    kept_out = {
        repository.slug.casefold()
        for repository in repositories
        if not repository.slack
    }

    def shown(slug: str) -> bool:
        return slug.casefold() not in kept_out

    items = [
        f"{item.repository}#{item.number}: {_bounded(item.text)}"
        + (f" <{item.url}|view>" if item.url else "")
        for item in result.discrepancies
        if shown(item.repository)
    ]
    items += [_truncated_text(slug) for slug in result.truncated if shown(slug)]
    items += [
        f"could not read {_bounded(error)}"
        for error in result.errors
        if shown(error.split(":", 1)[0])
    ]
    hidden = (
        sum(1 for item in result.discrepancies if not shown(item.repository))
        + sum(1 for slug in result.truncated if not shown(slug))
        + sum(1 for error in result.errors if not shown(error.split(":", 1)[0]))
    )
    if result.unreadable_history:
        items.append(_history_text(result.unreadable_history))
    if not (items or hidden):
        return None
    since = result.since.strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"*PR Warden audit of what {account} posted since {since}*"]
    lines += [f"• {item}" for item in items[:MAX_SLACK_ITEMS]]
    more = len(items) - MAX_SLACK_ITEMS
    if more > 0:
        lines.append(
            f"• and {more} more; `prwarden audit` on the reviewing host lists them"
        )
    if hidden:
        lines.append(
            f"• and {hidden} more in repositories kept out of Slack; "
            "`prwarden audit` on the reviewing host lists them"
        )
    return "\n".join(lines)


def _audit_file(settings: Settings) -> Path:
    return settings.state_file.parent / AUDIT_FILE_NAME


def _audited(settings: Settings) -> "dict[str, datetime]":
    """Return when each repository was last audited, as `audit.json` records it."""

    try:
        stored = json.loads(_audit_file(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    repositories = stored.get("repositories") if isinstance(stored, dict) else None
    if not isinstance(repositories, dict):
        return {}
    audited = {}
    for slug, value in repositories.items():
        moment = _time(value)
        if isinstance(slug, str) and moment is not None:
            audited[slug] = moment
    return audited


def due_windows(settings: Settings, now: datetime) -> "dict[str, datetime]":
    """Return where each repository due a daily audit starts, by folded slug.

    A repository is due once DAILY_HOURS have passed since its last audit, which a
    failed read does not move on, and its window starts there, at most MAX_DAYS
    back; one never audited reads the last DEFAULT_HOURS.
    """

    audited = _audited(settings)
    windows = {}
    for repository in settings.repositories:
        slug = repository.slug.casefold()
        last = audited.get(slug)
        if last is None:
            windows[slug] = now - timedelta(hours=DEFAULT_HOURS)
        elif now - last >= timedelta(hours=DAILY_HOURS):
            windows[slug] = max(last, now - timedelta(days=MAX_DAYS))
    return windows


def record_audit(
    settings: Settings, slugs: "Sequence[str]", checked_through: datetime
) -> None:
    """Remember that ``slugs`` were audited through ``checked_through``, atomically."""

    audited = {slug: moment.isoformat() for slug, moment in _audited(settings).items()}
    audited.update({slug: checked_through.isoformat() for slug in slugs})
    path = _audit_file(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as temporary:
        json.dump({"repositories": audited}, temporary, indent=2, sort_keys=True)
        temporary.write("\n")
    os.chmod(temporary.name, 0o600)
    os.replace(temporary.name, path)


def _history(settings: Settings) -> "tuple[list[dict[str, Any]], int]":
    return read_entries(settings.state_file.parent / HISTORY_DIRECTORY_NAME)


def daily_audit(
    settings: Settings,
    records: Mapping[str, Any],
    now: Optional[datetime] = None,
    print_line: Callable[[str], None] = print,
) -> None:
    """Audit once a day from a live run, and say what it found in Slack.

    Contained: the audit reports on the account, it does not review, so nothing
    here may fail a run or change its exit code. A failure is said in the run log.
    Only a repository read whole moves its window on, so one GitHub could not
    answer for is read again from the same place by the next run.
    """

    now = now or datetime.now(timezone.utc)
    windows = due_windows(settings, now)
    if not windows:
        return
    try:
        entries, unreadable = _history(settings)
        result = run_audit(
            settings, records, entries, windows, unreadable_history=unreadable
        )
        record_audit(settings, result.read, now)
    except Exception as error:  # contained: the audit must not fail the run
        print_line(
            f"Audit of the reviewer's posts did not run: {type(error).__name__}: "
            f"{error}"
        )
        return
    print_line("")
    for line in render(result, settings.reviewer_username):
        print_line(line)
    message = slack_message(result, settings.reviewer_username, settings.repositories)
    if message is None or not settings.slack_webhook_url:
        return
    try:
        send_slack_message(settings.slack_webhook_url, message)
    except (DeliveryError, DeliveryUncertainError) as error:
        # Not retried: the next audit reads a later window.
        print_line(f"Audit was not sent to Slack: {error}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prwarden audit",
        description=(
            "Compare what the reviewer account posted on GitHub with what PR Warden "
            "recorded posting. Reads only: no GitHub write, no model."
        ),
    )
    parser.add_argument(
        "--hours",
        type=int,
        default=DEFAULT_HOURS,
        help=f"read posts of the last HOURS hours (default {DEFAULT_HOURS})",
    )
    parser.add_argument("--repo", help="repository name or owner/repository slug")
    parser.add_argument("--env-file", type=Path, help="dotenv file to load")
    return parser


def main(argv: Sequence[str], print_line: Callable[[str], None] = print) -> int:
    """Print the audit; exit 1 when it found something or could not read it all."""

    parser = build_parser()
    args = parser.parse_args(argv)
    if not 1 <= args.hours <= MAX_DAYS * 24:
        parser.error(f"--hours must be between 1 and {MAX_DAYS * 24}")
    try:
        settings = load_settings(args.env_file)
        repositories = settings.repositories
        if args.repo:
            wanted = args.repo.casefold()
            repositories = tuple(
                repository
                for repository in repositories
                if wanted in (repository.slug.casefold(), repository.name.casefold())
            )
            if not repositories:
                raise ConfigError(f"No configured repository is named {args.repo}")
        github.pin_github_account(settings.reviewer_username, settings.repositories)
        with JsonStateStore(settings.state_file, lock_enabled=False) as store:
            records = dict(store.data["records"])
        entries, unreadable = _history(settings)
    except (ConfigError, StateError, HistoryError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    except CommandError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    since = datetime.now(timezone.utc) - timedelta(hours=args.hours)
    windows = {repository.slug.casefold(): since for repository in repositories}
    result = run_audit(
        settings,
        records,
        entries,
        windows,
        repositories,
        unreadable_history=unreadable,
    )
    for line in render(result, settings.reviewer_username):
        print_line(line)
    return 1 if result.discrepancies or not result.complete else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
