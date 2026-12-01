"""The checks reading falls back to another engine, as every review does."""

import io
import tempfile
import unittest
from dataclasses import dataclass, replace
from pathlib import Path
from unittest.mock import Mock, patch

import prwarden.cli as cli
from prwarden.engine import EngineError
from prwarden.models import PullRequestCheck, Repository
from prwarden.review import ReviewError
from prwarden.review_plan import review_plan
from prwarden.reviews_file import (
    CHECKS_LEVEL,
    apply_overrides,
    parse_reviews,
    settings_from_reviews,
)
from tests.test_review_plan import settings

SOURCE = "reviews.json"
QUOTA = "You've reached your overage limit. (code -32000)"


def reviews_payload(checks_engines):
    return {
        "types": {
            "code": {
                "review": {
                    "engines": [{"engine": "kiro", "model": "claude-sonnet-5.5"}]
                }
            },
            "checks": {"review": {"engines": checks_engines}},
        }
    }


TWO_READERS = [
    {"engine": "kiro", "model": "claude-haiku-5.5", "effort": "medium"},
    {"engine": "claude", "model": "claude-haiku-5-5"},
]


class ChecksFallbackConfigTests(unittest.TestCase):
    def test_the_checks_reading_may_name_a_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            reviews = parse_reviews(reviews_payload(TWO_READERS), SOURCE)
            plan = review_plan(settings_from_reviews(settings(directory), reviews))

        checks = plan.get(CHECKS_LEVEL)
        self.assertEqual(checks.settings.review_engine, "kiro")
        self.assertEqual(checks.settings.review_model, "claude-haiku-5.5")
        self.assertEqual(
            [(item.review_engine, item.review_model) for item in checks.fallbacks],
            [("claude", "claude-haiku-5-5")],
        )
        self.assertEqual(
            cli._describe_plan(plan)[1],
            "Checks reading: Claude Haiku 5.5 @ Kiro at medium effort, falling back "
            "to Claude Haiku 5.5 @ Claude.",
        )

    def test_no_fallback_keeps_the_checks_reading_to_its_first_engine(self) -> None:
        reviews = parse_reviews(reviews_payload(TWO_READERS), SOURCE)

        alone = apply_overrides(reviews, no_fallback=True).get(CHECKS_LEVEL)
        moved = apply_overrides(reviews, engine="codex").get(CHECKS_LEVEL)

        self.assertEqual([choice.engine for choice in alone.review.engines], ["kiro"])
        # Moving the reading to another engine keeps the fallback it names.
        self.assertEqual(
            [choice.engine for choice in moved.review.engines], ["codex", "claude"]
        )


@dataclass(frozen=True)
class Material:
    """The fields of a review's material that the checks reading replaces."""

    level: str = "code"
    check_logs: tuple = ()
    verification_candidates: tuple = ()
    design_candidates: tuple = ()
    docs_candidates: tuple = ()
    validation_error: object = None


class ChecksFallbackReadingTests(unittest.TestCase):
    FAILED = (PullRequestCheck("compile-code", "completed", "failure", check_id=5),)

    def setUp(self) -> None:
        self.addCleanup(cli._PRIMARY_ENGINE.reset)
        cli._PRIMARY_ENGINE.reset()
        for target, value in (
            ("prwarden.cli.read_check_logs", (Mock(text="log"),)),
            ("prwarden.cli.without_generated_files", Material()),
        ):
            stub = patch(target, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        self.diagnoses = (Mock(check="compile-code", category="code_defect"),)
        validate = patch(
            "prwarden.cli.validate_check_diagnoses", return_value=self.diagnoses
        )
        self.validate = validate.start()
        self.addCleanup(validate.stop)

    def read(self, directory, primary, fallback=None):
        base = settings(directory)
        primary_settings = replace(
            base, review_engine="kiro", review_model="claude-haiku-5.5"
        )
        fallback_settings = replace(
            base, review_engine="claude", review_model="claude-haiku-5-5"
        )
        stage = cli.ReviewStages(
            settings=primary_settings,
            engine=primary,
            fallback=(
                cli.FallbackReviewer(engine=fallback, settings=fallback_settings)
                if fallback is not None
                else None
            ),
        )
        repository = Repository("app", "owner/app", Path(directory))
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            result = cli._run_checks_level(
                stage, repository, repository, Mock(), Mock(), self.FAILED
            )
        return result, output.getvalue(), fallback_settings

    def test_an_engine_failure_hands_the_reading_to_the_fallback(self) -> None:
        """Kiro's spent quota on 2026-11-30 left six readings unread while every
        review type fell back."""

        primary, fallback = Mock(), Mock()
        primary.review.side_effect = EngineError(QUOTA)
        fallback.review.return_value = {"diagnoses": []}
        with tempfile.TemporaryDirectory() as directory:
            (diagnoses, reader), terminal, fallback_settings = self.read(
                directory, primary, fallback
            )

        self.assertEqual(diagnoses, self.diagnoses)
        # The note names the engine that read the checks, which was the fallback.
        self.assertIs(reader, fallback_settings)
        self.assertIn("kiro (claude-haiku-5.5) checks reading engine failed", terminal)
        self.assertIn("with claude (claude-haiku-5-5)", terminal)
        self.assertTrue(cli._PRIMARY_ENGINE.exhausted_reason)

    def test_a_spent_quota_reads_with_the_fallback_directly(self) -> None:
        cli._PRIMARY_ENGINE.record_exhausted(QUOTA)
        primary, fallback = Mock(), Mock()
        fallback.review.return_value = {"diagnoses": []}
        with tempfile.TemporaryDirectory() as directory:
            (diagnoses, reader), terminal, fallback_settings = self.read(
                directory, primary, fallback
            )

        primary.review.assert_not_called()
        self.assertEqual(diagnoses, self.diagnoses)
        self.assertIs(reader, fallback_settings)
        self.assertIn("reading why the checks failed with claude", terminal)

    def test_without_a_fallback_a_spent_quota_skips_the_reading(self) -> None:
        cli._PRIMARY_ENGINE.record_exhausted(QUOTA)
        primary = Mock()
        with tempfile.TemporaryDirectory() as directory:
            result, terminal, _ = self.read(directory, primary)

        primary.review.assert_not_called()
        self.assertEqual(result, ((), None))
        self.assertIn("Not reading why the checks failed", terminal)

    def test_a_rejected_answer_is_not_handed_to_the_fallback(self) -> None:
        """Shopping for an answer that passes validation would weaken it."""

        self.validate.side_effect = ReviewError("cites a line the head lacks")
        primary, fallback = Mock(), Mock()
        primary.review.return_value = {"diagnoses": []}
        with tempfile.TemporaryDirectory() as directory:
            result, terminal, _ = self.read(directory, primary, fallback)

        self.assertEqual(primary.review.call_count, 2)
        fallback.review.assert_not_called()
        self.assertEqual(result, ((), None))
        self.assertIn("Reading why the checks failed did not work", terminal)

    def test_every_engine_failing_costs_only_the_reading(self) -> None:
        primary, fallback = Mock(), Mock()
        primary.review.side_effect = EngineError("connection reset")
        fallback.review.side_effect = EngineError(QUOTA)
        with tempfile.TemporaryDirectory() as directory:
            result, terminal, _ = self.read(directory, primary, fallback)

        self.assertEqual(result, ((), None))
        self.assertIn("Reading why the checks failed did not work", terminal)
        # A fallback's quota is not the run's primary engine's.
        self.assertEqual(cli._PRIMARY_ENGINE.exhausted_reason, "")


if __name__ == "__main__":
    unittest.main()
