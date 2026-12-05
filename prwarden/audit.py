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
# A live run audits again once this long has passed since the last audit, so the
# first run of each working day does it whichever slot that is.
DAILY_HOURS = 20
# However long since the last audit, one reads at most this far back.
MAX_DAYS = 7

UNRECORDED = "unrecorded"
DUPLICATE = "duplicate"
MISSING = "missing"
UNCERTAIN_POSTED = "uncertain_posted"
UNCERTAIN_NOT_POSTED = "uncertain_not_posted"

RECORDED_STATUSES = ("delivered", "delivery_uncertain")
GITHUB_DESTINATIONS = ("github", "github-own")
# What each level of a history entry posted.
LEVEL_POSTS = {
    "code": "code review",
    "design": "design notes",
    "docs": "documentation notes",
}
# The head an LGTM comment names, as `format_lgtm_comment` writes it.
LGTM_HEAD = re.compile(r"`([0-9a-f]{12})`")


@dataclass(frozen=True)
class Recorded:
    """One GitHub post this host recorded making."""

    repository: str
    number: int
    receipt: str
    what: str
    status: str
    updated_at: Optional[datetime]
    # Whether the receipt is a review's, a conversation comment's, or either.
    review: Optional[bool]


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


def _from_state(key: str, record: Mapping[str, Any]) -> Optional[Recorded]:
    parts = key.split("#")
    receipt = _receipt(record.get("receipt_id"))
    status = record.get("status")
    if receipt is None or status not in RECORDED_STATUSES or len(parts) not in (3, 4):
        return None
    if not parts[1].isdigit():
        return None
    destination = parts[-1]
    if len(parts) == 3:
        if destination not in ("design", "docs"):
            return None
        what = "design notes" if destination == "design" else "documentation notes"
        review: Optional[bool] = False
    else:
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
    )


def _from_history(entry: Mapping[str, Any]) -> "list[Recorded]":
    destination = entry.get("destination")
    if destination not in GITHUB_DESTINATIONS:
        return []
    found = []
    for level in ("code", "design", "docs"):
        data = entry.get(level)
        if not isinstance(data, Mapping):
            continue
        receipt = _receipt(data.get("receipt"))
        if receipt is None or data.get("status") not in RECORDED_STATUSES:
            continue
        review: Optional[bool] = False
        if level == "code":
            review = True if destination == "github" else None
        found.append(
            Recorded(
                str(entry.get("repository", "")).casefold(),
                int(entry.get("pull_request", 0)),
                receipt,
                LEVEL_POSTS[level],
                str(data.get("status")),
                _time(entry.get("recorded_at")),
                review,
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
    found: "dict[tuple[str, int, str], Recorded]" = {}
    for recorded in candidates:
        if recorded is not None:
            key = (recorded.repository, recorded.number, recorded.receipt)
            found.setdefault(key, recorded)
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
    moment = _time(value)
    return moment.strftime("%Y-%m-%d %H:%M UTC") if moment else "at an unknown time"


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
    recorded post the window's posts do not hold, and raises when it cannot tell.
    """

    slug = repository.slug
    person = bool(repository.github_account)
    known = {(item.number, item.receipt) for item in recorded}
    found: "list[Discrepancy]" = []
    posted: "dict[tuple[int, str], str]" = {}
    approvals: "dict[tuple[int, str], list[Mapping[str, Any]]]" = {}
    lgtms: "dict[tuple[int, str], list[Mapping[str, Any]]]" = {}
    designs: "dict[int, list[Mapping[str, Any]]]" = {}

    items = [
        (review, _review_kind(review, person)) for review in posts.get("reviews", ())
    ] + [
        (comment, _comment_kind(str(comment.get("body") or "")))
        for comment in posts.get("comments", ())
    ]
    for item, kind in items:
        number, receipt = int(item["number"]), str(item["id"])
        posted[(number, receipt)] = kind or ""
        if kind is None:
            continue
        if kind == "approval":
            approvals.setdefault((number, str(item.get("commit"))), []).append(item)
        elif kind == "LGTM":
            head = LGTM_HEAD.search(str(item.get("body") or ""))
            if head:
                lgtms.setdefault((number, head.group(1)), []).append(item)
        elif kind == "design notes":
            designs.setdefault(number, []).append(item)
        if (number, receipt) not in known:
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

    for item in recorded:
        if item.updated_at is None or item.updated_at < since:
            continue
        uncertain = item.status == "delivery_uncertain"
        present = (item.number, item.receipt) in posted or exists(
            repository, item.number, item.receipt, item.review
        )
        if present and uncertain:
            kind, text = UNCERTAIN_POSTED, "did post"
        elif not present and uncertain:
            kind, text = UNCERTAIN_NOT_POSTED, "did not post"
        elif not present:
            kind, text = MISSING, "is no longer on GitHub"
        else:
            continue
        status = "uncertain" if uncertain else "delivered"
        found.append(
            Discrepancy(
                slug,
                item.number,
                kind,
                f"{item.what} recorded as {status} ({item.receipt}) {text}",
            )
        )
    return found


def run_audit(
    settings: Settings,
    records: Mapping[str, Any],
    entries: "Sequence[Mapping[str, Any]]",
    since: datetime,
    repositories: "Optional[Sequence[Repository]]" = None,
    read: "Callable[..., Mapping[str, Any]]" = github.list_account_posts,
    exists: "Callable[[Repository, int, str, Optional[bool]], bool]" = (
        github.post_exists
    ),
) -> AuditResult:
    """Audit each repository's posts since ``since``; GitHub must be pinned."""

    recorded = recorded_posts(records, entries)
    discrepancies: "list[Discrepancy]" = []
    errors: "list[str]" = []
    truncated: "list[str]" = []
    for repository in repositories or settings.repositories:
        account = github.reviewer_account(repository, settings.reviewer_username)
        slug = repository.slug.casefold()
        own = [item for item in recorded if item.repository == slug]
        try:
            posts = read(repository, account, since)
            discrepancies += audit_repository(
                repository, account, posts, own, since, exists
            )
        except CommandError as error:
            errors.append(f"{repository.slug}: {error}")
            continue
        if posts.get("truncated"):
            truncated.append(repository.slug)
    return AuditResult(since, tuple(discrepancies), tuple(errors), tuple(truncated))


def render(result: AuditResult, account: str) -> "list[str]":
    since = result.since.strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"Audit of what {account} posted since {since}:"]
    for item in result.discrepancies:
        link = f" {item.url}" if item.url else ""
        lines.append(f"  {item.repository}#{item.number}: {item.text}{link}")
    for slug in result.truncated:
        lines.append(
            f"  {slug}: more than {github.MAX_AUDITED_PULL_REQUESTS} pull requests "
            "were updated; the reviews of the rest were not read"
        )
    for error in result.errors:
        lines.append(f"  could not read {error}")
    if not (result.discrepancies or result.errors or result.truncated):
        lines.append("  everything posted matches what PR Warden recorded")
    return lines


def slack_message(
    result: AuditResult, account: str, repositories: "Sequence[Repository]"
) -> Optional[str]:
    """Return the Slack message for a result, or None when there is nothing to say.

    A repository kept out of Slack is counted, never named.
    """

    kept_out = {
        repository.slug.casefold()
        for repository in repositories
        if not repository.slack
    }
    shown = [
        item
        for item in result.discrepancies
        if item.repository.casefold() not in kept_out
    ]
    errors = [
        error
        for error in result.errors
        if error.split(":", 1)[0].casefold() not in kept_out
    ]
    hidden = len(result.discrepancies) - len(shown) + len(result.errors) - len(errors)
    if not (shown or errors or hidden):
        return None
    since = result.since.strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"*PR Warden audit of what {account} posted since {since}*"]
    for item in shown:
        link = f" <{item.url}|view>" if item.url else ""
        lines.append(f"• {item.repository}#{item.number}: {item.text}{link}")
    lines += [f"• could not read {error}" for error in errors]
    if hidden:
        lines.append(
            f"• and {hidden} more in repositories kept out of Slack; "
            "`prwarden audit` on the reviewing host lists them"
        )
    return "\n".join(lines)


def _audit_file(settings: Settings) -> Path:
    return settings.state_file.parent / AUDIT_FILE_NAME


def due_since(settings: Settings, now: datetime) -> Optional[datetime]:
    """Return where a daily audit starts, or None when one ran recently."""

    path = _audit_file(settings)
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        last = _time(stored.get("checked_through"))
    except FileNotFoundError:
        return now - timedelta(hours=DEFAULT_HOURS)
    except (OSError, ValueError, AttributeError):
        last = None
    if last is None:
        return now - timedelta(hours=DEFAULT_HOURS)
    if now - last < timedelta(hours=DAILY_HOURS):
        return None
    return max(last, now - timedelta(days=MAX_DAYS))


def record_audit(settings: Settings, checked_through: datetime) -> None:
    """Remember how far the audit read, atomically."""

    path = _audit_file(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as temporary:
        json.dump({"checked_through": checked_through.isoformat()}, temporary)
        temporary.write("\n")
    os.chmod(temporary.name, 0o600)
    os.replace(temporary.name, path)


def _history(settings: Settings) -> "list[dict[str, Any]]":
    entries, _ = read_entries(settings.state_file.parent / HISTORY_DIRECTORY_NAME)
    return entries


def daily_audit(
    settings: Settings,
    records: Mapping[str, Any],
    now: Optional[datetime] = None,
    print_line: Callable[[str], None] = print,
) -> None:
    """Audit once a day from a live run, and say what it found in Slack.

    Contained: the audit reports on the account, it does not review, so nothing
    here may fail a run or change its exit code. A failure is said in the run log.
    """

    now = now or datetime.now(timezone.utc)
    since = due_since(settings, now)
    if since is None:
        return
    try:
        result = run_audit(settings, records, _history(settings), since)
        record_audit(settings, now)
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
        entries = _history(settings)
    except (ConfigError, StateError, HistoryError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    except CommandError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    since = datetime.now(timezone.utc) - timedelta(hours=args.hours)
    result = run_audit(settings, records, entries, since, repositories)
    for line in render(result, settings.reviewer_username):
        print_line(line)
    return 1 if result.discrepancies or result.errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
