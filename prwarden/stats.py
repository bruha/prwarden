"""`prwarden stats`: totals across the review history on this host.

`prwarden history` says what each run did with each pull request; this adds those
lines up, per repository and in total: the reviews, the approvals and `LGTM`s, the
approvals withheld and why, the failures, what was posted, what the verifiers
rejected, and the model time and credits spent. It reads the history and nothing
else, so it asks neither GitHub nor a model anything.

A total covers only what the history keeps, `REVIEW_HISTORY_RETENTION_DAYS` of it,
so the output names the period it covers. What a delivery settles, an approval, an
`LGTM`, a withheld approval, a posted finding, is counted from live runs alone,
since a dry run delivers nothing; reviews, failures, rejected candidates, and spend
count dry runs too. A withheld approval's reason is text the history holds, printed
with control characters replaced, as `prwarden history` prints it.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from . import progress
from .config import ConfigError
from .history import (
    EXISTING_REVIEW_RECEIPT,
    FAILED,
    LEVELS,
    OWN_GITHUB_DESTINATION,
    SLACK_DESTINATION,
    HistoryError,
    history_location,
    local_moment,
    printable,
    read_entries,
    select,
)
from .models import SEVERITY_ORDER

SCHEMA_VERSION = 1
LABEL_WIDTH = 10
REASON_WIDTH = 100
ALL_REPOSITORIES = "All repositories"
DELIVERED = "delivered"
MERGE_CONFLICT = "merge_conflict"
# The code level's outcomes that withheld an approval.
WITHHELD_STATUSES = frozenset(("approval_withheld", MERGE_CONFLICT))
# What withheld an approval, under the names a history entry records it by.
WITHHELD_DETAILS = (
    ("policy_changes", "review policy"),
    ("unread_paths", "unread files"),
    ("outside_author", "outside author"),
    ("failed_checks", "failed checks"),
)
# The advisory levels, whose entries count what they posted and what their
# verifier rejected.
ADVISORY_LEVELS = LEVELS[1:]
# The order levels are listed in, as a run calls them; any other a history names
# follows in alphabetical order.
SPEND_LEVEL_ORDER = ("code", "design", "docs", "checks")


def _count(value: Any) -> int:
    """Return a count a history line holds, or 0 for anything that is not one."""

    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 0


def _number(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _level(entry: "Mapping[str, Any]", level: str) -> "Mapping[str, Any]":
    data = entry.get(level)
    return data if isinstance(data, Mapping) else {}


def _findings(data: "Mapping[str, Any]") -> "list[Any]":
    findings = data.get("findings")
    return findings if isinstance(findings, list) else []


def _shorten(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _withheld_reasons(code: "Mapping[str, Any]") -> "list[str]":
    """Return what withheld one approval: what the entry names, else its reason."""

    reasons = [label for name, label in WITHHELD_DETAILS if code.get(name)]
    if code.get("status") == MERGE_CONFLICT:
        reasons.append("merge conflict")
    if reasons:
        return reasons
    reason = printable(code.get("reason") or "")
    return [_shorten(reason, REASON_WIDTH) if reason else "no reason recorded"]


def _level_order(level: str) -> "tuple[int, str]":
    if level in SPEND_LEVEL_ORDER:
        return SPEND_LEVEL_ORDER.index(level), level
    return len(SPEND_LEVEL_ORDER), level


class Totals:
    """What a set of history entries adds up to."""

    def __init__(self) -> None:
        self.live = 0
        self.dry_run = 0
        self.approvals = 0
        self.lgtms = 0
        self.withheld = 0
        self.reasons: "dict[str, int]" = {}
        self.failed = {level: 0 for level in LEVELS}
        self.posted_code = {severity: 0 for severity in SEVERITY_ORDER}
        self.posted = {level: 0 for level in ADVISORY_LEVELS}
        self.rejected = {level: 0 for level in ADVISORY_LEVELS}
        self.seconds = 0.0
        self.invocations = 0
        self.spent_reviews = 0
        # None until an entry reports a cost: a review whose engine reports none
        # was not free.
        self.credits: Optional[float] = None
        self.credited_reviews = 0
        self.levels: "dict[str, dict[str, Any]]" = {}
        # Entries that spent without saying on which level, recorded before the
        # history kept the split. Their share is unknown, never zero.
        self.levels_unknown = 0

    def add(self, entry: "Mapping[str, Any]") -> None:
        live = entry.get("mode") == "live"
        if live:
            self.live += 1
            self._add_delivery(entry)
        else:
            self.dry_run += 1
        for level in LEVELS:
            if _level(entry, level).get("status") == FAILED:
                self.failed[level] += 1
        for level in ADVISORY_LEVELS:
            data = _level(entry, level)
            self.rejected[level] += _count(data.get("rejected"))
            if live and data.get("status") == DELIVERED:
                self.posted[level] += len(_findings(data))
        self._add_spend(entry.get("spent"))

    def _add_delivery(self, entry: "Mapping[str, Any]") -> None:
        code = _level(entry, "code")
        status = code.get("status")
        if status in WITHHELD_STATUSES:
            self.withheld += 1
            for reason in _withheld_reasons(code):
                self.reasons[reason] = self.reasons.get(reason, 0) + 1
            return
        # A head GitHub already held a review of was delivered by nobody this run.
        if status != DELIVERED or code.get("receipt") == EXISTING_REVIEW_RECEIPT:
            return
        findings = _findings(code)
        for finding in findings:
            severity = finding.get("severity") if isinstance(finding, Mapping) else None
            name = severity if severity in SEVERITY_ORDER else "unknown"
            self.posted_code[name] = self.posted_code.get(name, 0) + 1
        if findings:
            return
        # On the reviewer's own pull request a clean review is an LGTM comment, and
        # where reviews go to Slack an LGTM message; elsewhere it is an approval.
        if entry.get("destination") in (OWN_GITHUB_DESTINATION, SLACK_DESTINATION):
            self.lgtms += 1
        else:
            self.approvals += 1

    def _add_spend(self, spent: Any) -> None:
        if not isinstance(spent, Mapping):
            return
        invocations = _count(spent.get("invocations"))
        if not invocations:
            return
        self.spent_reviews += 1
        self.invocations += invocations
        self.seconds += _number(spent.get("seconds")) or 0.0
        credits = _number(spent.get("credits"))
        if credits is not None:
            self.credits = (self.credits or 0.0) + credits
            self.credited_reviews += 1
        levels = spent.get("levels")
        if not isinstance(levels, Mapping) or not levels:
            self.levels_unknown += 1
            return
        for level, data in levels.items():
            if not isinstance(data, Mapping):
                continue
            total = self.levels.setdefault(
                printable(level), {"seconds": 0.0, "invocations": 0, "credits": None}
            )
            total["seconds"] += _number(data.get("seconds")) or 0.0
            total["invocations"] += _count(data.get("invocations"))
            cost = _number(data.get("credits"))
            if cost is not None:
                total["credits"] = (total["credits"] or 0.0) + cost

    def document(self) -> "dict[str, Any]":
        """Return the totals as `--json` prints them, and as the text is drawn."""

        reviews = self.spent_reviews
        return {
            "reviews": {
                "total": self.live + self.dry_run,
                "live": self.live,
                "dry_run": self.dry_run,
            },
            "approvals": self.approvals,
            "lgtms": self.lgtms,
            "withheld": {"total": self.withheld, "reasons": dict(self.reasons)},
            "failed": dict(self.failed),
            "posted": {"code": dict(self.posted_code), **self.posted},
            "rejected": dict(self.rejected),
            "spent": {
                "seconds": round(self.seconds, 1),
                "invocations": self.invocations,
                "reviews": reviews,
                "credits": _rounded(self.credits, 2),
                "credited_reviews": self.credited_reviews,
                "per_review": {
                    "seconds": round(self.seconds / reviews, 1) if reviews else None,
                    "credits": (
                        _rounded(self.credits / self.credited_reviews, 2)
                        if self.credits is not None and self.credited_reviews
                        else None
                    ),
                },
                "levels": {
                    level: {
                        "seconds": round(data["seconds"], 1),
                        "invocations": data["invocations"],
                        "credits": _rounded(data["credits"], 2),
                    }
                    for level, data in sorted(
                        self.levels.items(), key=lambda item: _level_order(item[0])
                    )
                },
                "levels_unknown": self.levels_unknown,
            },
        }


def _rounded(value: Optional[float], digits: int) -> Optional[float]:
    return None if value is None else round(value, digits)


def summarize(
    entries: "Sequence[Mapping[str, Any]]",
    *,
    history_directory: Path,
    retention_days: int,
    days: Optional[int] = None,
    repository: Optional[str] = None,
    unreadable_lines: int = 0,
) -> "dict[str, Any]":
    """Return the totals of ``entries``, oldest first, per repository and overall."""

    groups: "dict[str, list[Mapping[str, Any]]]" = {}
    for entry in entries:
        groups.setdefault(str(entry.get("repository", "")).casefold(), []).append(entry)
    repositories: "dict[str, Any]" = {}
    overall = Totals()
    for key in sorted(groups):
        group = groups[key]
        totals = Totals()
        for entry in group:
            totals.add(entry)
            overall.add(entry)
        # Named as the newest entry spells it.
        repositories[str(group[-1].get("repository"))] = totals.document()
    return {
        "schema": SCHEMA_VERSION,
        "history_directory": str(history_directory),
        "retention_days": retention_days,
        "days": days,
        "repository": repository,
        "first_recorded_at": entries[0].get("recorded_at") if entries else None,
        "last_recorded_at": entries[-1].get("recorded_at") if entries else None,
        "unreadable_lines": unreadable_lines,
        "reviews": len(entries),
        "repositories": repositories,
        "total": overall.document(),
    }


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _line(label: str, text: str) -> str:
    return f"  {label:<{LABEL_WIDTH}}{text}"


def _more(text: str) -> str:
    return " " * (2 + LABEL_WIDTH) + text


def _window(days: Optional[int], retention_days: int) -> str:
    kept = _plural(retention_days, "day")
    if days is None:
        return f"on this host (kept {kept})"
    window = f"in the last {_plural(days, 'day')}"
    if days > retention_days:
        window += f" (the history keeps {kept})"
    return window


def _posted_code(counts: "Mapping[str, int]") -> str:
    total = sum(counts.values())
    text = _plural(total, "code finding")
    ordered = [name for name in SEVERITY_ORDER if name in counts]
    ordered += sorted(name for name in counts if name not in SEVERITY_ORDER)
    parts = [f"{counts[name]} {printable(name)}" for name in ordered if counts[name]]
    return f"{text} ({', '.join(parts)})" if parts else text


def _spend_lines(spent: "Mapping[str, Any]") -> "list[str]":
    reviews = spent["reviews"]
    if not reviews:
        return [_line("spent", "no model call recorded")]
    duration = progress.format_duration
    lines = [
        _line(
            "spent",
            f"{duration(spent['seconds'])} of model time across "
            f"{_plural(spent['invocations'], 'invocation')}, "
            f"{duration(spent['per_review']['seconds'])} per review",
        )
    ]
    credits = spent["credits"]
    if credits is not None:
        text = f"{credits:.2f} credits, {spent['per_review']['credits']:.2f} per review"
        if spent["credited_reviews"] < reviews:
            text += f", reported by {spent['credited_reviews']} of {reviews} reviews"
        lines.append(_more(text))
    parts = []
    for level, data in spent["levels"].items():
        part = f"{printable(level)} {duration(data['seconds'])}"
        if data["credits"] is not None:
            part += f", {data['credits']:.2f} credits"
        parts.append(part)
    if spent["levels_unknown"]:
        parts.append(f"unknown for {_plural(spent['levels_unknown'], 'review')}")
    lines.append(_more("by level: " + "; ".join(parts)))
    return lines


def _totals_lines(totals: "Mapping[str, Any]") -> "list[str]":
    reviews = totals["reviews"]
    withheld = totals["withheld"]
    failed = totals["failed"]
    posted = totals["posted"]
    rejected = totals["rejected"]
    lines = [
        _line(
            "reviews",
            f"{reviews['total']}: {reviews['live']} live, "
            f"{reviews['dry_run']} dry run",
        ),
        _line(
            "approved",
            f"{_plural(totals['approvals'], 'approval')}, "
            f"{_plural(totals['lgtms'], 'LGTM')}",
        ),
        _line("withheld", _plural(withheld["total"], "approval")),
    ]
    reasons = sorted(
        withheld["reasons"].items(), key=lambda item: (-item[1], item[0].casefold())
    )
    for reason, count in reasons:
        lines.append(_more(f"{count:>4}  {printable(reason)}"))
    lines.append(
        _line(
            "failed",
            f"{_plural(failed['code'], 'code review')}, "
            f"{_plural(failed['design'], 'design review')}, "
            f"{_plural(failed['docs'], 'documentation review')}",
        )
    )
    lines.append(
        _line(
            "posted",
            f"{_posted_code(posted['code'])}, "
            f"{_plural(posted['design'], 'design note')}, "
            f"{_plural(posted['docs'], 'documentation update')}",
        )
    )
    lines.append(
        _line(
            "rejected",
            f"{_plural(rejected['design'], 'design note')}, "
            f"{_plural(rejected['docs'], 'documentation update')}",
        )
    )
    lines.extend(_spend_lines(totals["spent"]))
    return lines


def render(document: "Mapping[str, Any]") -> "list[str]":
    """Return the lines the text output prints for a `summarize` document."""

    window = _window(document["days"], document["retention_days"])
    if not document["reviews"]:
        repository = document.get("repository")
        subject = f" of {printable(repository)}" if repository else ""
        return [f"No review{subject} recorded {window}."]
    first = local_moment(document["first_recorded_at"]) or "?"
    last = local_moment(document["last_recorded_at"]) or "?"
    lines = [
        f"Totals of {_plural(document['reviews'], 'review')} recorded {window}, "
        f"from {first} to {last}."
    ]
    repositories = document["repositories"]
    for name in sorted(repositories, key=str.casefold):
        lines.append("")
        lines.append(printable(name))
        lines.extend(_totals_lines(repositories[name]))
    if len(repositories) > 1:
        lines.append("")
        lines.append(ALL_REPOSITORIES)
        lines.extend(_totals_lines(document["total"]))
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prwarden stats",
        description=(
            "Total what PR Warden's runs on this host recorded, per repository and "
            "overall. Approvals, withheld approvals, and posted findings count live "
            "runs; a dry run delivers nothing. Reads local files only: no GitHub "
            "call, no model."
        ),
    )
    parser.add_argument("--repo", help="repository name or owner/repository slug")
    parser.add_argument(
        "--days", type=int, help="only reviews recorded in the last DAYS days"
    )
    parser.add_argument(
        "--json", action="store_true", help="print the totals as JSON"
    )
    parser.add_argument("--env-file", type=Path, help="dotenv file to load")
    parser.add_argument(
        "--state-file",
        type=Path,
        help="read the history kept beside this state file; overrides STATE_FILE",
    )
    return parser


def main(argv: Sequence[str], print_line: Callable[[str], None] = print) -> int:
    """Print the totals; exit 1 when part of the history was unreadable."""

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.days is not None and args.days < 1:
        parser.error("--days must be at least 1")
    try:
        directory, retention = history_location(args.env_file, args.state_file)
        entries, unreadable = read_entries(directory)
    except (ConfigError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    except HistoryError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    matching = select(entries, repository=args.repo, days=args.days)
    document = summarize(
        matching,
        history_directory=directory,
        retention_days=retention,
        days=args.days,
        repository=args.repo,
        unreadable_lines=unreadable,
    )
    if args.json:
        print_line(json.dumps(document, indent=2, sort_keys=True))
    else:
        for line in render(document):
            print_line(line)
    if unreadable:
        print(
            f"Note: {_plural(unreadable, 'history line')} in {directory} could not "
            f"be read and {'is' if unreadable == 1 else 'are'} left out of the "
            "totals",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
