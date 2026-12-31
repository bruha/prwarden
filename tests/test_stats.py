"""`prwarden stats`, which totals the review history on this host."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch

from prwarden import cli, stats


NOW = datetime.now(timezone.utc)
CODE_LEVELS = {"code": {"seconds": 120.0, "invocations": 2, "credits": 3.0}}


def finding(severity: str) -> "dict[str, Any]":
    return {"severity": severity, "title": "Title", "path": "app.py", "line": 1}


def entry(
    repository: str = "owner/app",
    number: int = 1,
    *,
    mode: str = "live",
    destination: str = "github",
    days_ago: float = 1,
    code: Optional["dict[str, Any]"] = None,
    design: Optional["dict[str, Any]"] = None,
    docs: Optional["dict[str, Any]"] = None,
    spent: Optional["dict[str, Any]"] = None,
    error: Optional[str] = None,
) -> "dict[str, Any]":
    moment = (NOW - timedelta(days=days_ago)).isoformat()
    value: "dict[str, Any]" = {
        "schema": 1,
        "run": "run-1",
        "started_at": moment,
        "recorded_at": moment,
        "mode": mode,
        "repository": repository,
        "name": repository.split("/")[1],
        "pull_request": number,
        "url": f"https://github.com/{repository}/pull/{number}",
        "title": "Title",
        "author": "author",
        "head": "a" * 40,
        "destination": destination,
    }
    for name, data in (("code", code), ("design", design), ("docs", docs)):
        if data is not None:
            value[name] = data
    if spent is not None:
        value["spent"] = spent
    if error is not None:
        value["error"] = error
    return value


def approved(**kwargs: Any) -> "dict[str, Any]":
    return entry(
        code={"status": "delivered", "receipt": "11", "findings": []}, **kwargs
    )


def fixture() -> "list[dict[str, Any]]":
    return [
        approved(
            spent={
                "seconds": 120.0,
                "invocations": 2,
                "credits": 3.0,
                "levels": CODE_LEVELS,
            }
        ),
        entry(
            number=2,
            code={
                "status": "delivered",
                "receipt": "12",
                "findings": [finding("high"), finding("medium"), finding("medium")],
            },
            design={"status": "delivered", "findings": [{}], "rejected": 2},
            docs={"status": "delivered", "findings": [{}], "rejected": 1},
            spent={
                "seconds": 300.0,
                "invocations": 4,
                "credits": 5.0,
                "levels": {
                    "code": {"seconds": 200.0, "invocations": 2, "credits": 4.0},
                    "design": {"seconds": 60.0, "invocations": 1, "credits": 0.5},
                    "docs": {"seconds": 40.0, "invocations": 1, "credits": 0.5},
                },
            },
        ),
        # Recorded before the history kept the split by level.
        entry(
            number=3,
            code={
                "status": "approval_withheld",
                "reason": "This pull request changes review policy.",
                "policy_changes": ["CODEOWNERS"],
            },
            spent={"seconds": 60.0, "invocations": 1, "credits": 1.0},
        ),
        entry(
            number=4,
            code={"status": "merge_conflict"},
            spent={"seconds": 30.0, "invocations": 1, "credits": None},
        ),
        entry(
            number=5,
            mode="dry_run",
            code={"status": "dry_run", "verdict": "approve", "findings": []},
            design={"status": "failed", "error": "provider refused"},
            spent={
                "seconds": 90.0,
                "invocations": 1,
                "credits": None,
                "levels": {
                    "code": {"seconds": 90.0, "invocations": 1, "credits": None}
                },
            },
        ),
        entry(
            number=6,
            code={"status": "failed", "error": "boom"},
            error="boom",
        ),
        entry(
            number=7,
            code={
                "status": "approval_withheld",
                "reason": "The review read 3 of 5 files.",
            },
        ),
        entry(
            "owner/other",
            8,
            destination="github-own",
            code={"status": "delivered", "receipt": "21", "findings": []},
        ),
        entry(
            "owner/other",
            9,
            destination="slack",
            code={"status": "delivered", "receipt": "slack", "findings": []},
        ),
        # A head GitHub already held a review of: no new approval.
        entry(
            "owner/other",
            10,
            code={"status": "delivered", "receipt": "existing-github-review"},
        ),
        approved(repository="owner/other", number=11, days_ago=20),
    ]


class StatsCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.home = Path(self.directory.name)
        self.history_directory = self.home / ".state" / "history"
        self.history_directory.mkdir(parents=True)
        environment = patch.dict(
            os.environ, {"PRWARDEN_HOME": str(self.home)}, clear=True
        )
        environment.start()
        self.addCleanup(environment.stop)

    def write(self, *entries: "dict[str, Any]", name: str = "run-1.jsonl") -> None:
        with (self.history_directory / name).open("a", encoding="utf-8") as handle:
            for value in entries:
                handle.write(json.dumps(value) + "\n")

    def run_main(self, *argv: str) -> "tuple[int, str, str]":
        """Run the command with every way out of this process made to fail.

        GitHub CLI and every review engine are subprocesses, and Slack and GitHub's
        status page are HTTP, so a call to either fails the test.
        """

        lines: "list[str]" = []
        refused = AssertionError("stats called something outside this host")
        with patch("sys.stderr", new_callable=StringIO) as errors, patch(
            "subprocess.run", side_effect=refused
        ), patch("subprocess.Popen", side_effect=refused), patch(
            "urllib.request.urlopen", side_effect=refused
        ):
            code = stats.main(list(argv), print_line=lines.append)
        return code, "\n".join(lines), errors.getvalue()

    def block(self, output: str, heading: str) -> str:
        """Return the lines printed under one repository's heading."""

        lines = output.splitlines()
        start = lines.index(heading)
        end = next(
            (
                index
                for index in range(start + 1, len(lines))
                if not lines[index].startswith(" ")
            ),
            len(lines),
        )
        return "\n".join(lines[start:end])

    def test_each_repository_and_all_of_them_get_every_total(self) -> None:
        self.write(*fixture())

        code, output, errors = self.run_main()

        self.assertEqual(code, 0, errors)
        self.assertIn(
            "Totals of 11 reviews recorded on this host (kept 14 days), from ", output
        )
        app = self.block(output, "owner/app")
        self.assertIn("reviews   7: 6 live, 1 dry run", app)
        self.assertIn("approved  1 approval, 0 LGTMs", app)
        self.assertIn("withheld  3 approvals", app)
        self.assertIn("1  review policy", app)
        self.assertIn("1  merge conflict", app)
        self.assertIn("1  The review read 3 of 5 files.", app)
        self.assertIn(
            "failed    1 code review, 1 design review, 0 documentation reviews", app
        )
        self.assertIn(
            "posted    3 code findings (1 high, 2 medium), 1 design note, "
            "1 documentation update",
            app,
        )
        self.assertIn("rejected  2 design notes, 1 documentation update", app)
        self.assertIn(
            "spent     10m of model time across 9 invocations, 2m per review", app
        )
        self.assertIn("9.00 credits, 3.00 per review, reported by 3 of 5 reviews", app)
        self.assertIn(
            "by level: code 6m50s, 7.00 credits; design 1m, 0.50 credits; "
            "docs 40s, 0.50 credits; unknown for 2 reviews",
            app,
        )
        other = self.block(output, "owner/other")
        self.assertIn("reviews   4: 4 live, 0 dry run", other)
        # The LGTM comment on the reviewer's own pull request and the one sent to
        # Slack; the head GitHub already held a review of is neither.
        self.assertIn("approved  1 approval, 2 LGTMs", other)
        self.assertIn("withheld  0 approvals", other)
        self.assertIn("spent     no model call recorded", other)
        total = self.block(output, "All repositories")
        self.assertIn("reviews   11: 10 live, 1 dry run", total)
        self.assertIn("approved  2 approvals, 2 LGTMs", total)

    def test_json_carries_the_totals_the_text_shows(self) -> None:
        self.write(*fixture())

        code, output, _ = self.run_main("--json")
        _, text, _ = self.run_main()

        self.assertEqual(code, 0)
        document = json.loads(output)
        self.assertEqual(document["retention_days"], 14)
        self.assertEqual(document["unreadable_lines"], 0)
        self.assertEqual(document["reviews"], 11)
        app = document["repositories"]["owner/app"]
        self.assertEqual(app["reviews"], {"total": 7, "live": 6, "dry_run": 1})
        self.assertEqual(app["approvals"], 1)
        self.assertEqual(app["lgtms"], 0)
        self.assertEqual(
            app["withheld"],
            {
                "total": 3,
                "reasons": {
                    "merge conflict": 1,
                    "review policy": 1,
                    "The review read 3 of 5 files.": 1,
                },
            },
        )
        self.assertEqual(app["failed"], {"code": 1, "design": 1, "docs": 0})
        self.assertEqual(
            app["posted"],
            {
                "code": {"critical": 0, "high": 1, "medium": 2, "low": 0},
                "design": 1,
                "docs": 1,
            },
        )
        self.assertEqual(app["rejected"], {"design": 2, "docs": 1})
        spent = app["spent"]
        self.assertEqual(spent["seconds"], 600.0)
        self.assertEqual(spent["invocations"], 9)
        self.assertEqual(spent["reviews"], 5)
        self.assertEqual(spent["credits"], 9.0)
        self.assertEqual(spent["credited_reviews"], 3)
        self.assertEqual(spent["per_review"], {"seconds": 120.0, "credits": 3.0})
        self.assertEqual(
            spent["levels"],
            {
                "code": {"seconds": 410.0, "invocations": 5, "credits": 7.0},
                "design": {"seconds": 60.0, "invocations": 1, "credits": 0.5},
                "docs": {"seconds": 40.0, "invocations": 1, "credits": 0.5},
            },
        )
        self.assertEqual(spent["levels_unknown"], 2)
        # The text is rendered from these totals, so each number it shows is here.
        self.assertEqual(stats.render(document), text.splitlines())
        self.assertEqual(document["total"]["approvals"], 2)
        self.assertEqual(document["total"]["lgtms"], 2)

    def test_days_keeps_only_the_recent_reviews_and_says_so(self) -> None:
        self.write(*fixture())

        code, output, _ = self.run_main("--days", "7")

        self.assertEqual(code, 0)
        self.assertIn("Totals of 10 reviews recorded in the last 7 days, from ", output)
        self.assertIn(
            "reviews   3: 3 live, 0 dry run", self.block(output, "owner/other")
        )

    def test_days_beyond_what_the_history_keeps_says_what_it_keeps(self) -> None:
        self.write(approved())

        _, output, _ = self.run_main("--days", "30")

        self.assertIn(
            "recorded in the last 30 days (the history keeps 14 days), from ", output
        )

    def test_repo_keeps_one_repository_named_without_regard_to_case(self) -> None:
        self.write(*fixture())

        code, output, _ = self.run_main("--repo", "OWNER/OTHER", "--json")

        self.assertEqual(code, 0)
        document = json.loads(output)
        self.assertEqual(list(document["repositories"]), ["owner/other"])
        self.assertEqual(document["total"]["reviews"]["total"], 4)

    def test_one_repository_is_not_repeated_as_a_total(self) -> None:
        self.write(approved())

        _, output, _ = self.run_main()

        self.assertIn("owner/app", output)
        self.assertNotIn("All repositories", output)

    def test_a_split_never_recorded_is_unknown_never_zero(self) -> None:
        self.write(
            approved(spent={"seconds": 60.0, "invocations": 1, "credits": None})
        )

        _, output, _ = self.run_main()
        _, document, _ = self.run_main("--json")

        self.assertIn("by level: unknown for 1 review", output)
        self.assertNotIn("code 0s", output)
        spent = json.loads(document)["total"]["spent"]
        self.assertEqual(spent["levels"], {})
        self.assertEqual(spent["levels_unknown"], 1)
        # No review reported a cost, which is not a free review.
        self.assertIsNone(spent["credits"])
        self.assertIsNone(spent["per_review"]["credits"])
        self.assertNotIn("credits", output)

    def test_text_from_the_history_cannot_drive_the_terminal(self) -> None:
        self.write(
            entry(code={"status": "approval_withheld", "reason": "Held \x1b]0;x\x07"})
        )

        _, output, _ = self.run_main()

        self.assertNotIn("\x1b", output)
        self.assertIn("1  Held ?]0;x?", output)

    def test_nothing_recorded_says_so_and_succeeds(self) -> None:
        code, output, _ = self.run_main()

        self.assertEqual(code, 0)
        self.assertIn("No review recorded on this host (kept 14 days).", output)

    def test_an_unreadable_history_is_not_reported_as_complete(self) -> None:
        self.write(approved())
        (self.history_directory / "run-2.jsonl").write_text("{broken\n")

        code, output, errors = self.run_main()

        self.assertEqual(code, 1)
        self.assertIn("approved  1 approval, 0 LGTMs", output)
        self.assertIn("1 history line", errors)

    def test_an_unreadable_history_is_counted_in_json_too(self) -> None:
        self.write(approved())
        (self.history_directory / "run-2.jsonl").write_text("{broken\n")

        code, output, _ = self.run_main("--json")

        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["unreadable_lines"], 1)

    def test_days_must_be_positive(self) -> None:
        with patch("sys.stderr", new_callable=StringIO), self.assertRaises(
            SystemExit
        ) as exit_:
            stats.main(["--days", "0"], print_line=lambda line: None)
        self.assertEqual(exit_.exception.code, 2)

    def test_the_command_is_dispatched_before_the_review_parser(self) -> None:
        with patch("prwarden.stats.main", return_value=0) as entry_point:
            self.assertEqual(cli.main(["stats", "--json"]), 0)
        entry_point.assert_called_once_with(["--json"])


if __name__ == "__main__":
    unittest.main()
