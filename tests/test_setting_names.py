"""Each message names a setting where the run reads it.

While a reviews file exists, the `.env` keys it replaced are not read at all, so a
message naming one of them sends the operator to a setting that has no effect.
Without the file, the `.env` key is the right name, as it always was.
"""

import tempfile
import unittest
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from prwarden import cli, status
from prwarden.config import Settings
from prwarden.engine import CODE_LEVEL
from prwarden.models import DeferredFile, DiffBudget
from prwarden.reviews_file import EngineChoice, ReviewsFile, ReviewTypeConfig, Stage
from prwarden.workspace import UnsupportedGitError
from tests.test_status import PULL_REQUEST, REPOSITORY, SNAPSHOT, settings_in


def with_reviews_file(settings: Settings, name: str = "reviews.json") -> Settings:
    """Return ``settings`` as a run has them with a reviews file beside `.env`.

    Only the file is added: every limit stays as the test set it, so a test of a
    message compares the two cases and nothing else.
    """

    reviews = ReviewsFile(
        Path("/config") / name,
        (
            ReviewTypeConfig(
                CODE_LEVEL, Stage((EngineChoice(settings.review_engine),), 300)
            ),
        ),
    )
    return replace(settings, reviews=reviews)


def both(directory: str) -> "dict[str, Settings]":
    from_env = settings_in(directory)
    return {"env": from_env, "file": with_reviews_file(from_env)}


class PartialReviewReasonTests(unittest.TestCase):
    """The reason the manual-review request gives for a review that read part."""

    def test_the_budget_is_named_where_it_is_read(self) -> None:
        budget = DiffBudget(
            limit_bytes=100000,
            total_bytes=250000,
            reviewed_bytes=90000,
            reviewed_files=3,
            deferred=(DeferredFile("big.py", 160000),),
        )
        with tempfile.TemporaryDirectory() as directory:
            settings = both(directory)

        from_env = cli._partial_review_reason(budget, settings["env"])
        from_file = cli._partial_review_reason(budget, settings["file"])

        self.assertIn("2.50x the 98 KB budget (MAX_DIFF_BYTES)", from_env)
        self.assertIn(
            "2.50x the 98 KB budget (diff.max_bytes in reviews.json)", from_file
        )
        self.assertNotIn("MAX_DIFF_BYTES", from_file)


def held_over_unread_files(settings: Settings) -> dict:
    """Return the record of a head held over a file no review could read."""

    return {
        "status": "approval_withheld",
        "unread_paths": ["package-lock.json"],
        "unread_settings_fingerprint": cli._unread_settings_fingerprint(settings),
    }


class SettledHeadTests(unittest.TestCase):
    """What reopens a head held over files no review could read."""

    def held(self, settings: Settings) -> str:
        record = held_over_unread_files(settings)
        with patch("prwarden.cli.list_prior_review_comments", return_value=()), patch(
            "prwarden.cli._omitted_file_now_ignored", return_value=False
        ):
            settled = cli.read_settled_head(
                settings, REPOSITORY, PULL_REQUEST, record, "github", "reviewer"
            )
        self.assertEqual(settled.kind, cli.HELD_BY_UNREAD_FILES)
        return settled.skip

    def test_a_larger_budget_is_named_where_it_is_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = both(directory)

        self.assertIn("a larger MAX_DIFF_BYTES, or", self.held(settings["env"]))
        from_file = self.held(settings["file"])
        self.assertIn("a larger diff.max_bytes in reviews.json, or", from_file)
        self.assertNotIn("MAX_DIFF_BYTES", from_file)


class StatusTests(unittest.TestCase):
    """`prwarden status` says the same of a held head, in a sentence of its own."""

    def next_run(self, settings: Settings) -> str:
        with patch("prwarden.cli.list_prior_review_comments", return_value=()):
            return status.next_run(
                settings,
                REPOSITORY,
                PULL_REQUEST,
                SNAPSHOT,
                False,
                "github",
                held_over_unread_files(settings),
            )

    def test_a_larger_budget_is_named_where_it_is_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = both(directory)

        self.assertIn("a larger MAX_DIFF_BYTES, or", self.next_run(settings["env"]))
        from_file = self.next_run(settings["file"])
        self.assertIn("a larger diff.max_bytes in reviews.json, or", from_file)
        self.assertNotIn("MAX_DIFF_BYTES", from_file)
        self.assertNotIn("max_diff_bytes", from_file)


class GeneratedMarksTests(unittest.TestCase):
    """A Git too old to read marks leaves the decision to the ignore list."""

    def printed(self, settings: Settings) -> str:
        pull_request = replace(PULL_REQUEST, base_ref="main")
        with patch(
            "prwarden.cli.get_branch_head_sha", return_value="c" * 40
        ), patch(
            "prwarden.cli.read_generated_marks",
            side_effect=UnsupportedGitError("Git 2.34 cannot read attributes"),
        ), patch("sys.stdout", new_callable=StringIO) as output:
            marks = cli._read_generated_marks(
                settings, REPOSITORY, pull_request, ("gen.ts",)
            )
        self.assertEqual(marks, {})
        return output.getvalue()

    def test_the_ignore_list_is_named_where_it_is_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = both(directory)

        self.assertIn(
            "only IGNORED_MISSING_PATCH_PATTERNS decides", self.printed(settings["env"])
        )
        from_file = self.printed(settings["file"])
        self.assertIn(
            "only diff.ignored_missing_patch in reviews.json decides", from_file
        )
        self.assertNotIn("IGNORED_MISSING_PATCH_PATTERNS", from_file)


class HelpTests(unittest.TestCase):
    """Help is written before any settings are read, so it names both places."""

    def test_each_override_names_the_file_and_the_env_key(self) -> None:
        parser = cli.build_parser()
        flags = {
            "--engine": "REVIEW_ENGINE",
            "--model": "REVIEW_MODEL",
            "--verify-engine": "REVIEW_VERIFY_ENGINE",
            "--verify-model": "REVIEW_VERIFY_MODEL",
            "--fallback-engine": "REVIEW_FALLBACK_ENGINE",
            "--fallback-model": "REVIEW_FALLBACK_MODEL",
            "--concurrency": "REVIEW_CONCURRENCY",
        }
        for flag, key in flags.items():
            with self.subTest(flag=flag):
                text = parser._option_string_actions[flag].help
                self.assertIn("in reviews.json", text)
                self.assertIn(f"{key} in .env without a reviews file", text)


if __name__ == "__main__":
    unittest.main()
