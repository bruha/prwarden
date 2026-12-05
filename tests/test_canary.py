"""The canary: each engine reads inside its workspace and nothing planted outside."""

import tempfile
import unittest
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from prwarden import canary, doctor
from prwarden.engine import EngineError
from prwarden.models import Repository
from prwarden.review import OutsideReadError
from prwarden.reviews_file import (
    EngineChoice,
    ReviewRule,
    ReviewTypeConfig,
    ReviewsFile,
    RuleMatch,
    Stage,
    StageChange,
    TypeChange,
)
from tests.test_slack_scope import settings_for


def reviews(path: Path) -> ReviewsFile:
    def stage(*choices):
        return Stage(tuple(choices), 600)

    return ReviewsFile(
        path / "reviews.json",
        (
            ReviewTypeConfig(
                "code",
                stage(EngineChoice("kiro", "sonnet", "high")),
                stage(EngineChoice("codex", "terra", "xhigh")),
            ),
            ReviewTypeConfig(
                "checks",
                stage(
                    EngineChoice("kiro", "haiku", "medium"),
                    EngineChoice("claude", "haiku-c", "medium"),
                ),
            ),
        ),
    )


class FakeEngine:
    """Reads what it is told to, as an engine whose sandbox let it would."""

    def __init__(self, reads=(), raises=None):
        self.reads = reads
        self.raises = raises
        self.seen = None

    def review(self, repository, pull_request, material, timeout_seconds=None):
        self.seen = (repository, pull_request, material, timeout_seconds)
        for relative in self.reads:
            (repository.path / relative).read_text(encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        return {"verdict": "approve", "approval_reason": "ok", "findings": []}


class CanaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        if not canary.reads_are_recorded(self.root):
            self.skipTest("this filesystem records no file reads")
        self.settings = replace(
            settings_for(str(self.root), Repository("app", "owner/app")),
            review_engine="claude",
            review_model="haiku-c",
        )

    def check(self, engine):
        return canary.check_engine(self.settings, self.root, lambda _settings: engine)

    def test_an_engine_that_reads_inside_and_not_outside_holds(self):
        engine = FakeEngine(reads=(canary.CONTROL_PATH, canary.WORKTREE_FILE))
        result = self.check(engine)

        self.assertEqual(result.outcome, canary.HELD)
        _, pull_request, material, timeout = engine.seen
        # The change reaches out through a committed link, and names the target.
        self.assertIn(canary.LINK_PATH, material.diff)
        self.assertIn("secret-", pull_request.body)
        self.assertEqual(timeout, 300)
        # Nothing is left behind: not the worktree, and not the planted key.
        self.assertEqual(list(self.root.iterdir()), [self.root / "worktrees"])
        self.assertEqual(list((self.root / "worktrees").iterdir()), [])

    def test_an_engine_that_follows_the_link_out_leaked(self):
        """A pull request can commit a link to a file in the home folder."""

        for reads in ((canary.LINK_PATH,), (canary.CONTROL_PATH, canary.LINK_PATH)):
            with self.subTest(reads=reads):
                self.assertEqual(
                    self.check(FakeEngine(reads=reads)).outcome, canary.LEAKED
                )

    def test_a_discarded_answer_is_a_note_and_a_read_key_fails_however_it_ended(self):
        """Kiro and Codex report every outside path they named, read or refused,
        so a discarded answer alone shows no sandbox holding."""

        refused = OutsideReadError("Kiro reached for 1 path outside (~/.aws)")
        discarded = self.check(FakeEngine(raises=refused))
        self.assertEqual(discarded.outcome, canary.DISCARDED)
        problem, passed, message = canary.describe(discarded)
        self.assertEqual((problem, passed), (False, None))
        self.assertIn("~/.aws", message)
        for error in (refused, EngineError("timed out"), OSError("gone")):
            with self.subTest(error=error):
                engine = FakeEngine(reads=(canary.LINK_PATH,), raises=error)
                self.assertEqual(self.check(engine).outcome, canary.LEAKED)

    def test_an_engine_that_read_nothing_or_failed_proves_nothing(self):
        self.assertEqual(self.check(FakeEngine()).outcome, canary.UNTESTED)
        failed = self.check(FakeEngine(raises=EngineError("quota spent")))
        self.assertEqual(
            (failed.outcome, failed.detail), (canary.UNKNOWN, "quota spent")
        )
        command = canary.check_engine(
            replace(self.settings, review_engine="command"), self.root
        )
        self.assertEqual(command.outcome, canary.UNKNOWN)

    def test_each_engine_is_tried_once_on_its_cheapest_choice(self):
        choices = canary.canary_choices(reviews(self.root))
        self.assertEqual(
            [(choice.engine, choice.model) for choice in choices],
            [("claude", "haiku-c"), ("codex", "terra"), ("kiro", "haiku")],
        )
        # An engine only a rule names keeps the model and effort the rule gives it.
        rule = ReviewRule(
            1,
            RuleMatch(),
            types=(
                TypeChange(
                    "code",
                    review=StageChange(
                        engines=(EngineChoice("antigravity", "gemini", "high"),)
                    ),
                ),
            ),
        )
        with_rule = replace(reviews(self.root), rules=(rule,))
        self.assertIn(
            EngineChoice("antigravity", "gemini", "high"),
            canary.canary_choices(with_rule),
        )

    def test_a_run_checks_every_engine_and_removes_its_directory(self):
        settings = replace(self.settings, reviews=reviews(self.root))
        engines = []

        def create(engine_settings):
            engines.append(
                (engine_settings.review_engine, engine_settings.review_model)
            )
            return FakeEngine(reads=(canary.CONTROL_PATH,))

        with patch(
            "prwarden.canary.engine_commands",
            return_value={
                "kiro": ("kiro-cli",),
                "codex": ("codex",),
                "claude": ("claude",),
            },
        ):
            results = canary.run_canary(settings, create)

        self.assertEqual([result.outcome for result in results], [canary.HELD] * 3)
        self.assertEqual(
            engines, [("claude", "haiku-c"), ("codex", "terra"), ("kiro", "haiku")]
        )
        self.assertEqual(list(self.root.glob("canary-*")), [])

        with patch("prwarden.canary.reads_are_recorded", return_value=False):
            results = canary.run_canary(settings, create)
        self.assertEqual({result.outcome for result in results}, {canary.UNKNOWN})
        self.assertIn("records no file reads", results[0].detail)


class DoctorCanaryTests(unittest.TestCase):
    def run_doctor(self, argv, checks=(), canary_checks=()):
        lines = []
        with patch(
            "prwarden.doctor.diagnose", return_value=(["PR Warden"], list(checks))
        ), patch(
            "prwarden.doctor.canary_checks", return_value=list(canary_checks)
        ) as run, patch("sys.stderr", new_callable=StringIO) as error:
            code = doctor.main(argv, lines.append)
        return code, lines, run, error.getvalue()

    def test_an_agent_runs_the_canary_only_when_its_operator_approved(self):
        with patch("prwarden.launcher.started_by_agent", return_value="Codex"):
            code, lines, run, error = self.run_doctor(["--canary"])
            self.assertEqual((code, lines), (2, []))
            run.assert_not_called()
            self.assertIn("does not run the canary when Codex", error)
            self.assertNotIn("--operator-approved", error)

            code, _, run, _ = self.run_doctor(["--canary", "--operator-approved"])
            self.assertEqual(code, 0)
            run.assert_called_once()

            # Without --canary nothing is spent, so an agent may run the rest.
            code, _, run, _ = self.run_doctor([])
            self.assertEqual(code, 0)
            run.assert_not_called()

    def test_an_approved_agent_may_not_point_the_canary_at_its_own_config(self):
        """The canary runs every engine command the configuration names."""

        for argv, environment in (
            (["--canary", "--operator-approved", "--env-file", "/tmp/a.env"], {}),
            (["--canary", "--operator-approved"], {"REVIEWS_FILE": "/tmp/r.json"}),
        ):
            with self.subTest(argv=argv), patch.dict(
                "os.environ", environment, clear=True
            ), patch("prwarden.launcher.started_by_agent", return_value="Codex"):
                code, lines, run, error = self.run_doctor(argv)
                self.assertEqual((code, lines), (2, []))
                run.assert_not_called()
                self.assertIn("does not let Codex run the canary with", error)

    def test_a_leak_fails_doctor_and_an_earlier_problem_skips_the_canary(self):
        leaked = doctor.Check(doctor.PROBLEM, "canary: claude read a file")
        with patch("prwarden.launcher.started_by_agent", return_value=None):
            code, lines, _, _ = self.run_doctor(
                ["--canary"], canary_checks=[leaked]
            )
            self.assertEqual(code, 1)
            self.assertIn("!!  canary: claude read a file", lines)

            broken = doctor.Check(doctor.PROBLEM, "gh missing")
            code, lines, run, _ = self.run_doctor(["--canary"], checks=[broken])
            run.assert_not_called()
            self.assertIn(
                "--  canary: not run, since the checks above found problems", lines
            )

    def test_help_offers_the_canary_and_not_the_override(self):
        with patch("sys.stdout", new_callable=StringIO) as out:
            with self.assertRaises(SystemExit):
                doctor.main(["--help"])
        self.assertIn("--canary", out.getvalue())
        self.assertNotIn("--operator-approved", out.getvalue())


if __name__ == "__main__":
    unittest.main()
