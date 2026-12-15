"""`prwarden status`: what PR Warden decided on one pull request, and what is next."""

import json
import tempfile
import unittest
from dataclasses import replace
from io import StringIO
from pathlib import Path
from typing import Optional
from unittest.mock import patch

from prwarden import cli, status
from prwarden.commands import CommandError
from prwarden.config import Settings
from prwarden.github import read_pull_request
from prwarden.history import ReviewHistory, ReviewRecord
from prwarden.models import (
    PriorReviewComment,
    PullRequest,
    PullRequestCheck,
    PullRequestSnapshot,
    Repository,
)
from prwarden.state import JsonStateStore


REPOSITORY = Repository("app", "owner/app")
HEAD = "a" * 40
PULL_REQUEST = PullRequest(
    7, "Add a feature", "", "author", HEAD, "https://github.com/owner/app/pull/7"
)
SNAPSHOT = PullRequestSnapshot(
    head_sha=HEAD,
    state="open",
    is_draft=False,
    labels=frozenset(),
    changed_files=1,
    mergeable=True,
    base_ref="main",
    author_association="MEMBER",
    public=False,
)
FAILED_BUILD = (PullRequestCheck("build", "completed", "failure"),)


def settings_in(directory: str) -> Settings:
    root = Path(directory)
    return Settings(
        reviewer_username="reviewer",
        repositories=[REPOSITORY],
        dry_run=False,
        slack_webhook_url=None,
        state_file=root / "state.json",
        review_engine="antigravity",
        review_engine_command=("agy",),
        review_engine_env_allowlist=(),
        review_model=None,
        review_timeout_seconds=300,
        max_diff_bytes=100000,
        max_findings=10,
        excluded_pr_labels=frozenset({"in progress"}),
    )


def head_key(destination: str = "github") -> str:
    return f"owner/app#7#{HEAD}#{destination}"


class NextRunTests(unittest.TestCase):
    """What the next run does, read from the record a run would read."""

    def report(
        self,
        record: "Optional[dict]" = None,
        *,
        snapshot: PullRequestSnapshot = SNAPSHOT,
        merged: bool = False,
        pull_request: PullRequest = PULL_REQUEST,
        checks: "tuple[PullRequestCheck, ...]" = (),
        required: "Optional[dict[str, bool]]" = None,
        reviewed: bool = False,
        comments: "tuple[PriorReviewComment, ...]" = (),
        signed_off_by: Optional[str] = None,
        resolved: bool = False,
    ) -> dict:
        records = {} if record is None else {head_key(): record}
        # The run's own functions, which status asks through the run's decision.
        with tempfile.TemporaryDirectory() as directory, patch(
            "prwarden.cli.list_pull_request_checks", return_value=checks
        ), patch("prwarden.cli.check_requirements", return_value=required), patch(
            "prwarden.cli.has_current_review", return_value=reviewed
        ), patch("prwarden.github.has_current_review", return_value=reviewed), patch(
            "prwarden.cli.list_prior_review_comments", return_value=comments
        ), patch("prwarden.cli.policy_signoff", return_value=signed_off_by), patch(
            "prwarden.cli.delivered_review_findings_resolved", return_value=resolved
        ), patch("sys.stdout", new_callable=StringIO):
            return status.build_report(
                settings_in(directory),
                REPOSITORY,
                pull_request,
                snapshot,
                merged,
                records,
                [],
            )

    def test_a_pull_request_no_run_lists_says_why(self) -> None:
        for kwargs, expected in (
            ({"merged": True, "snapshot": replace(SNAPSHOT, state="closed")}, "merged"),
            ({"snapshot": replace(SNAPSHOT, state="closed")}, "closed"),
            ({"snapshot": replace(SNAPSHOT, is_draft=True)}, "draft"),
            (
                {"snapshot": replace(SNAPSHOT, labels=frozenset({"in progress"}))},
                "excluded label in progress",
            ),
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, self.report(**kwargs)["next_run"])

    def test_a_head_with_no_record_is_reviewed(self) -> None:
        report = self.report()

        self.assertEqual(report["next_run"], "Reviews this head.")
        self.assertIsNone(report["recorded"])

    def test_a_head_the_reviewer_already_reviewed_is_skipped(self) -> None:
        self.assertIn("already has a review", self.report(reviewed=True)["next_run"])

    def test_a_delivered_head_is_skipped_until_a_new_push(self) -> None:
        report = self.report({"status": "delivered", "receipt_id": "5"})

        self.assertIn("Skips this head", report["next_run"])

    def test_an_approval_held_by_a_check_that_still_fails_waits_for_it(self) -> None:
        report = self.report(
            {
                "status": "approval_withheld",
                "reason": "GitHub check build failed at this head",
                "failed_checks": ["build"],
                "blocking_comment_ids": [],
            },
            checks=FAILED_BUILD,
        )

        self.assertEqual(
            report["next_run"],
            "Waits for check build to pass; a re-run that passes or a new push "
            "reopens it.",
        )
        self.assertEqual(report["recorded"]["failed_checks"], ["build"])
        # An empty list says nothing, and is left out.
        self.assertNotIn("blocking_comment_ids", report["recorded"])

    def test_an_approval_held_by_a_check_that_now_passes_is_reviewed_again(
        self,
    ) -> None:
        report = self.report(
            {"status": "approval_withheld", "failed_checks": ["build"]}
        )

        self.assertIn("fails at this head any more", report["next_run"])

    def test_a_check_github_does_not_require_no_longer_holds_it(self) -> None:
        report = self.report(
            {"status": "approval_withheld", "failed_checks": ["build"]},
            checks=FAILED_BUILD,
            required={"build": False, "test": True},
        )

        self.assertIn("fails at this head any more", report["next_run"])

    def test_a_delivered_head_whose_findings_are_resolved_is_reviewed_again(
        self,
    ) -> None:
        """The run reconsiders the approval once every posted finding is resolved;
        status once still said it skipped the head."""

        report = self.report({"status": "delivered", "receipt_id": "5"}, resolved=True)

        self.assertIn("Reviews this head again", report["next_run"])
        self.assertIn("findings are resolved", report["next_run"])

    def test_a_signed_off_review_policy_change_is_reviewed_again(self) -> None:
        """Status once said "Waits for a person" after a person had signed off."""

        report = self.report(
            {"status": "approval_withheld", "policy_changes": ["CODEOWNERS"]},
            signed_off_by="maintainer",
        )

        self.assertIn("Reviews this head again", report["next_run"])
        self.assertIn("@maintainer signed off", report["next_run"])

    def test_feedback_that_still_holds_the_approval_keeps_it_withheld(self) -> None:
        comment = PriorReviewComment("c1", "review", "colleague", "Fix this.")
        record = {
            "status": "approval_withheld",
            "blocking_comment_ids": ["c1"],
            "feedback_fingerprint": cli._feedback_fingerprint((comment,)),
        }

        held = self.report(record, comments=(comment,))
        resolved = self.report(record, comments=(replace(comment, resolved=True),))

        self.assertIn("Stays withheld while the review comments", held["next_run"])
        self.assertIn("Reviews this head again", resolved["next_run"])

    def test_checks_it_cannot_read_are_an_error_never_an_answer(self) -> None:
        with patch(
            "prwarden.cli.list_pull_request_checks",
            side_effect=CommandError("HTTP 502"),
        ), self.assertRaises(CommandError):
            status.next_run(
                settings_in(tempfile.gettempdir()),
                REPOSITORY,
                PULL_REQUEST,
                SNAPSHOT,
                False,
                "github",
                {"status": "approval_withheld", "failed_checks": ["build"]},
            )

    def test_a_merge_conflict_against_an_unmoved_base_is_skipped(self) -> None:
        with patch("prwarden.cli.get_branch_head_sha", return_value="b" * 40):
            report = self.report({"status": "merge_conflict", "base_sha": "b" * 40})

        self.assertIn(
            "Skips this head: merge conflict already recorded", report["next_run"]
        )

    def test_unread_files_are_reported_without_fetching_the_base_branchs_marks(
        self,
    ) -> None:
        """Reading the marks can fetch into a managed clone, and status writes
        nothing; it says what it did not check instead."""

        with tempfile.TemporaryDirectory() as directory:
            record = {
                "status": "approval_withheld",
                "unread_paths": ["package-lock.json"],
                "unread_settings_fingerprint": cli._unread_settings_fingerprint(
                    settings_in(directory)
                ),
            }
        with patch("prwarden.cli._read_generated_marks") as marks:
            report = self.report(record)

        marks.assert_not_called()
        self.assertIn("package-lock.json cannot be read", report["next_run"])
        self.assertIn("status does not check", report["next_run"])

    def test_a_review_policy_change_waits_for_a_person(self) -> None:
        report = self.report(
            {"status": "approval_withheld", "policy_changes": ["CODEOWNERS"]}
        )

        self.assertIn("Waits for a person with write access", report["next_run"])
        self.assertIn("CODEOWNERS", report["next_run"])

    def test_an_outside_author_stays_withheld(self) -> None:
        report = self.report(
            {"status": "approval_withheld", "outside_author": True},
            snapshot=replace(SNAPSHOT, public=True, author_association="NONE"),
        )

        self.assertIn("a maintainer approves it", report["next_run"])
        self.assertTrue(report["outside_contributor"])

    def test_the_reviewers_own_pull_request_is_routed_away_from_an_approval(
        self,
    ) -> None:
        own = replace(PULL_REQUEST, author="Reviewer")

        report = self.report(pull_request=own)

        self.assertEqual(report["destination"], "slack")
        self.assertIn("Slack, not GitHub", report["route"])

        with patch.object(status, "_destination", return_value="github-own"):
            report = self.report(pull_request=own)

        self.assertIn("LGTM comment", report["route"])

    def test_a_failed_review_is_tried_again(self) -> None:
        report = self.report({"status": "failed", "error": "gh timed out"})

        self.assertEqual(
            report["next_run"],
            "Reviews this head again; the last review failed: gh timed out",
        )


class StatusCommandTests(unittest.TestCase):
    def run_status(
        self,
        directory: str,
        argv: "list[str]",
        *,
        read: object = (PULL_REQUEST, SNAPSHOT, False),
    ) -> "tuple[int, str, str]":
        side_effect = read if isinstance(read, Exception) else None
        with patch(
            "prwarden.status.load_settings", return_value=settings_in(directory)
        ), patch("prwarden.github.pin_github_account"), patch(
            "prwarden.github.read_pull_request",
            return_value=None if side_effect else read,
            side_effect=side_effect,
        ), patch(
            "prwarden.github.has_current_review", return_value=False
        ), patch(
            "prwarden.cli.list_prior_review_comments", return_value=()
        ), patch(
            "sys.stderr", new_callable=StringIO
        ) as errors:
            lines: "list[str]" = []
            code = status.main(argv, print_line=lines.append)
        return code, "\n".join(lines), errors.getvalue()

    def record_review(self, directory: str, title: str = "Add a feature") -> None:
        root = Path(directory)
        pull_request = replace(PULL_REQUEST, title=title)
        record = ReviewRecord(
            REPOSITORY, pull_request, run="run-1", live=True, destination="github"
        )
        record.code_result((), approve=False, reason="r")
        with JsonStateStore(root / "state.json") as store:
            store.set_status(
                head_key(),
                "approval_withheld",
                reason="GitHub check build failed at this head",
                failed_checks=["build"],
            )
            record.observe_state({}, store.pull_request_records("owner/app", 7))
        ReviewHistory(root / "history" / "run-1.jsonl").append(record.entry())

    def test_it_says_what_was_decided_why_and_what_is_next(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.record_review(directory)

            with patch(
                "prwarden.cli.list_pull_request_checks", return_value=FAILED_BUILD
            ), patch("prwarden.cli.check_requirements", return_value=None):
                code, output, _ = self.run_status(
                    directory, ["--repo", "app", "--pr", "7"]
                )

        self.assertEqual(code, 0)
        self.assertIn(
            "Recorded: approval withheld: GitHub check build failed at this head",
            output,
        )
        self.assertIn("Next run: Waits for check build to pass", output)
        self.assertIn("Last review of this head:", output)

    def test_json_carries_the_same_report(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.record_review(directory)

            with patch("prwarden.cli.list_pull_request_checks", return_value=()):
                code, output, _ = self.run_status(
                    directory, ["--repo", "owner/app", "--pr", "7", "--json"]
                )

        self.assertEqual(code, 0)
        report = json.loads(output)
        self.assertEqual(report["recorded"]["status"], "approval_withheld")
        self.assertEqual(report["reviews_recorded"], 1)
        self.assertEqual(
            report["latest_review"]["code"]["failed_checks"], ["build"]
        )
        self.assertIn("summary", report["latest_review"]["code"])

    def test_text_the_pull_request_wrote_cannot_drive_the_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            hostile = replace(PULL_REQUEST, title="Fix \033[2Jthings")

            code, output, _ = self.run_status(
                directory,
                ["--repo", "app", "--pr", "7"],
                read=(hostile, SNAPSHOT, False),
            )

        self.assertEqual(code, 0)
        self.assertNotIn("\033", output)

    def test_github_it_cannot_read_is_an_error_never_a_guess(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            code, output, errors = self.run_status(
                directory,
                ["--repo", "app", "--pr", "7"],
                read=CommandError("HTTP 502"),
            )

        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("HTTP 502", errors)

    def test_checks_it_cannot_read_fail_the_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.record_review(directory)

            with patch(
                "prwarden.cli.list_pull_request_checks",
                side_effect=CommandError("HTTP 502"),
            ):
                code, output, errors = self.run_status(
                    directory, ["--repo", "app", "--pr", "7", "--json"]
                )

        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("HTTP 502", errors)

    def test_a_pull_request_that_changes_while_read_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch(
            "prwarden.status.build_report",
            side_effect=cli.PullRequestIneligibleError("pull request became a draft"),
        ):
            code, output, errors = self.run_status(
                directory, ["--repo", "app", "--pr", "7"]
            )

        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("changed while it was read", errors)

    def test_what_the_runs_checks_print_is_cleaned_and_kept_off_the_report(
        self,
    ) -> None:
        def noisy(*_: object) -> dict:
            print("      -> marks now leave \033[2Jevil.txt needing no review")
            raise CommandError("HTTP 502")

        with tempfile.TemporaryDirectory() as directory, patch(
            "prwarden.status.build_report", side_effect=noisy
        ):
            code, output, errors = self.run_status(
                directory, ["--repo", "app", "--pr", "7", "--json"]
            )

        self.assertEqual((code, output), (1, ""))
        self.assertIn("evil.txt", errors)
        self.assertNotIn("\033", errors)

    def test_an_unconfigured_repository_is_a_configuration_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            code, _, errors = self.run_status(
                directory, ["--repo", "other", "--pr", "7"]
            )

        self.assertEqual(code, 2)
        self.assertIn("No configured repository is named other", errors)

    def test_it_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.run_status(directory, ["--repo", "app", "--pr", "7"])

            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_the_command_is_dispatched_before_the_review_parser(self) -> None:
        with patch("prwarden.status.main", return_value=0) as entry:
            self.assertEqual(cli.main(["status", "--repo", "app", "--pr", "7"]), 0)
        entry.assert_called_once_with(["--repo", "app", "--pr", "7"])


class ReadPullRequestTests(unittest.TestCase):
    def test_a_merged_pull_request_reads_like_an_open_one(self) -> None:
        payload = {
            "title": "Add a feature",
            "body": None,
            "user": {"login": "author", "type": "User"},
            "html_url": "https://github.com/owner/app/pull/7",
            "head": {"sha": HEAD, "ref": "feat/x"},
            "base": {"ref": "main", "repo": {"private": True}},
            "state": "closed",
            "merged_at": "2026-12-01T00:00:00Z",
            "draft": False,
            "labels": [],
            "changed_files": 2,
            "mergeable": None,
            "author_association": "MEMBER",
        }
        with patch("prwarden.github.run_cmd", return_value=json.dumps(payload)):
            pull_request, snapshot, merged = read_pull_request(REPOSITORY, 7)

        self.assertTrue(merged)
        self.assertEqual(snapshot.state, "closed")
        self.assertEqual(
            (pull_request.author, pull_request.head_sha, pull_request.base_ref),
            ("author", HEAD, "main"),
        )


if __name__ == "__main__":
    unittest.main()
