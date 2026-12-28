import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

from prwarden import config, setup_wizard
from prwarden.commands import CommandError
from prwarden.config import ConfigError, load_env_file, load_repositories
from prwarden.delivery import DeliveryError, DeliveryUncertainError
from prwarden.paths import PACKAGE_ROOT, Locations
from prwarden.reviews_file import load_reviews_file, plan_summary
from prwarden.setup_wizard import Prompter, SetupError
from prwarden.tools import TOOLS_BY_KEY, ToolState


class ScriptedPrompter(Prompter):
    """Answers each question with the next scripted answer, recording all of it."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.transcript = []
        super().__init__(self._answer, self._answer, self.transcript.append)

    def _answer(self, question):
        self.transcript.append(question)
        if not self.answers:
            raise AssertionError(f"no answer scripted for {question!r}")
        return self.answers.pop(0)


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class WizardTests(unittest.TestCase):
    def setUp(self) -> None:
        # The suite may itself run under a coding agent, which switching to live
        # refuses; the refusal has tests of its own.
        agent = patch("prwarden.launcher.started_by_agent", return_value=None)
        agent.start()
        self.addCleanup(agent.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.locations = Locations(
            "user",
            self.root / "config",
            self.root / "state",
            self.root / "share" / "checkouts",
        )
        self.clone = self.root / "src" / "private"
        self.clone.mkdir(parents=True)
        # Setup reads back what it wrote, as a run would, from here alone.
        for patcher in (
            patch.dict(os.environ, {}, clear=True),
            patch.object(config, "default_locations", return_value=self.locations),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        ready = [
            ToolState(TOOLS_BY_KEY[key], f"/opt/bin/{key}", "1.0", True)
            for key in ("gh", "claude", "kiro")
        ]
        for target, value in (
            ("github_accounts", (["reviewer", "owner"], "reviewer")),
            ("ensure_tools", ready),
        ):
            stub = patch(f"prwarden.setup_wizard.{target}", return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        for target, value in (
            ("pin_github_account", None),
            ("repository_size", 2048),
        ):
            stub = patch(f"prwarden.setup_wizard.github.{target}", return_value=value)
            stub.start()
            self.addCleanup(stub.stop)

        def reachable(repository):
            # The private repository can be read only by its owner's account.
            if repository.slug == "owner/private" and not repository.github_account:
                raise CommandError("HTTP 404")
            return repository.slug

        stub = patch(
            "prwarden.setup_wizard.github.repository_reachable", side_effect=reachable
        )
        stub.start()
        self.addCleanup(stub.stop)

    def run_wizard(self, answers):
        prompter = ScriptedPrompter(answers)
        result = setup_wizard.interactive(prompter, self.locations)
        self.assertEqual(prompter.answers, [], "every scripted answer was asked for")
        return result, prompter

    ANSWERS = [
        "",  # review as the active account
        "",  # review with the first engine found
        "",  # verify with the next one
        "acme/app owner/private",
        "",  # acme/app: let PR Warden clone it
        None,  # owner/private: the clone, filled in by the test
        "",  # no Slack
        "",  # no Jira
        "",  # the recommended rules
        "n",  # no preview
        "n",  # stay dry
    ]

    def answers(self, **changes):
        answers = list(self.ANSWERS)
        answers[5] = str(self.clone)
        for index, value in changes.items():
            answers[int(index[1:])] = value
        return answers

    def test_the_engines_chosen_win_over_ones_the_shell_exports(self) -> None:
        """Setup read its answers back through the environment, so an exported
        REVIEW_ENGINE replaced the engine just chosen."""

        os.environ.update({"REVIEW_ENGINE": "codex", "REVIEW_MODEL": "gpt-x"})

        self.run_wizard(self.answers())

        code = load_reviews_file(self.locations.reviews_file).get("code")
        self.assertEqual(code.review.engines[0].engine, "claude")
        self.assertIsNone(code.review.engines[0].model)
        self.assertEqual(os.environ["REVIEW_ENGINE"], "codex")

    def test_a_new_configuration_is_written_dry_and_private(self) -> None:
        result, prompter = self.run_wizard(self.answers())

        self.assertEqual(result, 0)
        env_file = self.locations.env_file
        self.assertEqual(mode(env_file), 0o600)
        self.assertEqual(mode(self.locations.repositories_file), 0o600)
        with patch.dict(os.environ, {}, clear=True):
            values = load_env_file(env_file)
        self.assertEqual(values["AUTO_REVIEW_DRY_RUN"], "1")
        self.assertEqual(values["GITHUB_REVIEWER_USERNAME"], "reviewer")
        self.assertNotIn("SLACK_WEBHOOK_URL", values)
        # The engines chosen are in the reviews file, and only there.
        self.assertNotIn("REVIEW_ENGINE", values)
        self.assertEqual(mode(self.locations.reviews_file), 0o600)
        reviews = load_reviews_file(self.locations.reviews_file)
        code = reviews.get("code")
        self.assertEqual(code.review.engines[0].engine, "claude")
        self.assertEqual(code.verify.engines[0].engine, "kiro")
        self.assertEqual(
            list(self.locations.config_directory.glob(".env.before-*")), []
        )
        # The recommended rules, on the engine chosen, naming no model.
        documentation, dependencies = reviews.rules
        self.assertEqual(documentation.match.files, ("*.md", "docs/"))
        self.assertEqual(documentation.order, ("docs", "code"))
        (lighter,) = documentation.types[0].review.engines
        self.assertEqual(
            (lighter.engine, lighter.model, lighter.effort), ("claude", None, "medium")
        )
        self.assertEqual(dependencies.match.labels, ("dependencies",))
        self.assertEqual(dependencies.order, ("code",))
        self.assertIn(
            "Added 2 recommended rules to reviews.json:", "\n".join(prompter.transcript)
        )

        app, private = load_repositories(
            self.locations.repositories_file, self.locations.checkouts_directory
        )
        self.assertTrue(app.managed_checkout)
        self.assertFalse(app.slack)
        self.assertEqual(private.path, self.clone)
        self.assertEqual(private.github_account, "owner")
        # The clone is announced with where it goes and how large it is.
        question = next(
            line for line in prompter.transcript if "acme/app: path" in line
        )
        managed = self.locations.checkouts_directory / "acme" / "app"
        self.assertIn(str(managed), question)
        self.assertIn("about 2 MB", question)

    def test_declining_the_recommended_rules_writes_none(self) -> None:
        self.run_wizard(self.answers(a8="n"))

        self.assertEqual(load_reviews_file(self.locations.reviews_file).rules, ())

    def test_an_existing_configuration_is_kept_unless_replacing_it_is_confirmed(
        self,
    ) -> None:
        self.locations.config_directory.mkdir(parents=True)
        self.locations.env_file.write_text("KEEP=1\n", encoding="utf-8")

        result, _ = self.run_wizard(["n"])

        self.assertEqual(result, 0)
        self.assertEqual(self.locations.env_file.read_text(), "KEEP=1\n")

        self.run_wizard(["y", *self.answers()])
        backups = list(self.locations.config_directory.glob(".env.before-setup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), "KEEP=1\n")

    def test_going_live_opens_the_gate_and_offers_the_schedule(self) -> None:
        with patch("prwarden.setup_wizard.schedule.install", return_value=0) as install:
            self.run_wizard(self.answers(a10="y") + ["y"])

        with patch.dict(os.environ, {}, clear=True):
            values = load_env_file(self.locations.env_file)
        self.assertEqual(values["AUTO_REVIEW_DRY_RUN"], "0")
        install.assert_called_once()

    def test_a_webhook_is_tested_kept_secret_and_turns_slack_on(self) -> None:
        hook = "https://hooks.slack.com/services/T000/B000/XXXX"
        answers = self.answers()
        # Slack yes, a webhook already made, the webhook, both repositories.
        answers[6:7] = ["y", "y", hook, ""]
        with patch("prwarden.delivery.send_slack_message") as send:
            _, prompter = self.run_wizard(answers)

        send.assert_called_once_with(hook, setup_wizard.SLACK_TEST_MESSAGE)
        self.assertFalse(any(hook in line for line in prompter.transcript))
        with patch.dict(os.environ, {}, clear=True):
            values = load_env_file(self.locations.env_file)
        self.assertEqual(values["SLACK_WEBHOOK_URL"], hook)
        entries = json.loads(self.locations.repositories_file.read_text())
        self.assertTrue(all("slack" not in entry for entry in entries))

    def test_without_a_webhook_slack_opens_with_the_app_filled_in(self) -> None:
        hook = "https://hooks.slack.com/services/T000/B000/XXXX"
        answers = self.answers()
        # Slack yes, no webhook yet, open the page, the webhook, the first only.
        answers[6:7] = ["y", "n", "", hook, "1"]
        with patch("prwarden.delivery.send_slack_message"), patch(
            "prwarden.setup_wizard.open_in_browser", return_value=True
        ) as opened:
            self.run_wizard(answers)

        url = opened.call_args[0][0]
        self.assertTrue(url.startswith("https://api.slack.com/apps?new_app=1&"))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        manifest = json.loads(query["manifest_json"][0])
        scopes = manifest["oauth_config"]["scopes"]
        self.assertEqual(scopes["bot"], ["incoming-webhook"])
        self.assertTrue(
            manifest["settings"]["incoming_webhooks"]["incoming_webhooks_enabled"]
        )
        self.assertIn("bot_user", manifest["features"])
        # A repository left out of Slack is never named there.
        app, private = load_repositories(
            self.locations.repositories_file, self.locations.checkouts_directory
        )
        self.assertTrue(app.slack)
        self.assertFalse(private.slack)

    def test_a_page_that_cannot_open_is_given_as_an_address(self) -> None:
        answers = self.answers()
        answers[6:7] = ["y", "n", "", ""]  # the URL is skipped in the end
        with patch("prwarden.setup_wizard.open_in_browser", return_value=False):
            _, prompter = self.run_wizard(answers)

        self.assertTrue(
            any(setup_wizard.slack_app_url() in line for line in prompter.transcript)
        )
        entries = json.loads(self.locations.repositories_file.read_text())
        self.assertTrue(all(entry["slack"] is False for entry in entries))
        self.assertTrue(
            any("prwarden setup --slack" in line for line in prompter.transcript)
        )

    def test_a_webhook_slack_refuses_is_asked_for_again(self) -> None:
        bad = "https://hooks.slack.com/services/T000/B000/GONE"
        good = "https://hooks.slack.com/services/T000/B000/XXXX"
        answers = self.answers()
        answers[6:7] = [
            "y",
            "y",
            "https://hooks.slack.com/triggers/T000/1/abc",  # Workflow Builder
            bad,
            good,
            "",
        ]
        refused = DeliveryError("Slack rejected the message: HTTP 404 no_service")
        with patch(
            "prwarden.delivery.send_slack_message", side_effect=[refused, "http-200"]
        ) as send:
            _, prompter = self.run_wizard(answers)

        self.assertEqual([call[0][0] for call in send.call_args_list], [bad, good])
        self.assertTrue(any("no_service" in line for line in prompter.transcript))
        with patch.dict(os.environ, {}, clear=True):
            values = load_env_file(self.locations.env_file)
        self.assertEqual(values["SLACK_WEBHOOK_URL"], good)

    def test_an_unreachable_slack_keeps_the_webhook_only_when_told_to(self) -> None:
        first = "https://hooks.slack.com/services/T000/B000/FIRST"
        second = "https://hooks.slack.com/services/T000/B000/SECOND"
        answers = self.answers()
        # Slack is unreachable both times: the first is not kept, the second is.
        answers[6:7] = ["y", "y", first, "n", second, "y", ""]
        offline = DeliveryUncertainError("Slack delivery outcome is uncertain")
        with patch(
            "prwarden.delivery.send_slack_message", side_effect=[offline, offline]
        ):
            _, prompter = self.run_wizard(answers)

        with patch.dict(os.environ, {}, clear=True):
            values = load_env_file(self.locations.env_file)
        self.assertEqual(values["SLACK_WEBHOOK_URL"], second)
        asked = [line for line in prompter.transcript if "Keep this URL" in line]
        self.assertEqual(len(asked), 2)

    def test_a_repository_nobody_can_read_is_skipped(self) -> None:
        answers = self.answers(a3="acme/app nobody/secret")
        del answers[5]  # no path is asked for the unreadable one

        def reachable(repository):
            if repository.slug == "nobody/secret":
                raise CommandError("HTTP 404")
            return repository.slug

        with patch(
            "prwarden.setup_wizard.github.repository_reachable", side_effect=reachable
        ):
            _, prompter = self.run_wizard(answers)

        entries = json.loads(self.locations.repositories_file.read_text())
        self.assertEqual([entry["slug"] for entry in entries], ["acme/app"])
        self.assertTrue(
            any("Skipped nobody/secret" in line for line in prompter.transcript)
        )


class SetEnvValueTests(unittest.TestCase):
    def test_one_value_changes_and_everything_else_stays(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(
                "# AUTO_REVIEW_DRY_RUN=1 is the default\nAUTO_REVIEW_DRY_RUN=1\n"
                "REVIEW_ENGINE=kiro\n",
                encoding="utf-8",
            )

            setup_wizard.set_env_value(path, "AUTO_REVIEW_DRY_RUN", "0")

            self.assertEqual(
                path.read_text(),
                "# AUTO_REVIEW_DRY_RUN=1 is the default\nAUTO_REVIEW_DRY_RUN=0\n"
                "REVIEW_ENGINE=kiro\n",
            )
            self.assertEqual(mode(path), 0o600)


class ImportTests(unittest.TestCase):
    def setUp(self) -> None:
        # The import reads the checkout's `.env` with `load_env_file`, which also
        # exports every value it reads. Each test gets its own environment, so the
        # REPOSITORIES_FILE and STATE_FILE it exports never reach a later test, where
        # the launcher refuses an agent-started run that sets them.
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.checkout = self.root / "projects" / "prwarden"
        (self.checkout / ".state").mkdir(parents=True)
        env_file = self.checkout / ".env"
        env_file.write_text(
            "AUTO_REVIEW_DRY_RUN=0\nREPOSITORIES_FILE=repositories.json\n"
            "STATE_FILE=.state/review-state.json\n"
            "GITHUB_COMMENT_TEMPLATE_FILE=github-comment.md\n",
            encoding="utf-8",
        )
        env_file.chmod(0o600)
        (self.checkout / "repositories.json").write_text(
            '[{"slug": "acme/app", "path": "../app"}, {"slug": "acme/lib"}]',
            encoding="utf-8",
        )
        (self.checkout / ".state" / "review-state.json").write_text(
            '{"records": {}}', encoding="utf-8"
        )
        self.locations = Locations(
            "user",
            self.root / "config",
            self.root / "state",
            self.root / "share" / "checkouts",
        )

    def test_configuration_and_delivery_records_carry_over(self) -> None:
        """Without the records every open pull request would be posted to again."""

        result = setup_wizard.import_checkout(
            self.checkout, self.locations, lambda line: None
        )

        self.assertEqual(result, 0)
        with patch.dict(os.environ, {}, clear=True):
            values = load_env_file(self.locations.env_file)
        self.assertEqual(values["AUTO_REVIEW_DRY_RUN"], "0")
        self.assertNotIn("REPOSITORIES_FILE", values)
        self.assertNotIn("STATE_FILE", values)
        self.assertEqual(
            values["GITHUB_COMMENT_TEMPLATE_FILE"],
            str(self.checkout / "github-comment.md"),
        )
        app, lib = load_repositories(
            self.locations.repositories_file, self.locations.checkouts_directory
        )
        self.assertEqual(app.path, self.root / "projects" / "app")
        self.assertTrue(lib.managed_checkout)
        self.assertEqual(
            self.locations.state_file.read_text(encoding="utf-8"), '{"records": {}}'
        )
        self.assertEqual(mode(self.locations.state_file), 0o600)

    def test_nothing_is_merged_into_an_existing_installation(self) -> None:
        self.locations.state_directory.mkdir(parents=True)
        self.locations.state_file.write_text("{}", encoding="utf-8")

        with self.assertRaisesRegex(SetupError, "already exists"):
            setup_wizard.import_checkout(self.checkout, self.locations, print)
        self.assertFalse(self.locations.env_file.exists())

    def test_the_review_types_carry_over(self) -> None:
        example = (PACKAGE_ROOT / "reviews.example.json").read_text(encoding="utf-8")
        (self.checkout / "reviews.json").write_text(example, encoding="utf-8")
        with (self.checkout / ".env").open("a", encoding="utf-8") as env:
            env.write("REVIEWS_FILE=reviews.json\n")

        setup_wizard.import_checkout(self.checkout, self.locations, lambda line: None)

        self.assertEqual(
            self.locations.reviews_file.read_text(encoding="utf-8"), example
        )
        self.assertEqual(mode(self.locations.reviews_file), 0o600)
        with patch.dict(os.environ, {}, clear=True):
            self.assertNotIn(
                "REVIEWS_FILE", load_env_file(self.locations.env_file)
            )

    def test_review_types_no_run_could_read_stop_the_import(self) -> None:
        (self.checkout / "reviews.json").write_text('{"types": {}}', encoding="utf-8")

        with self.assertRaises(ConfigError):
            setup_wizard.import_checkout(self.checkout, self.locations, print)
        self.assertFalse(self.locations.env_file.exists())
        self.assertFalse(self.locations.reviews_file.exists())


class WriteReviewsFileTests(unittest.TestCase):
    """`setup --reviews` moves `.env`'s review engines into the file only when the
    file plans exactly the reviews `.env` did."""

    ENV = (
        "GITHUB_REVIEWER_USERNAME=reviewer\n"
        "REVIEW_ENGINE=kiro\nREVIEW_MODEL=claude-sonnet-5.5\nREVIEW_EFFORT=high\n"
        "REVIEW_VERIFY_ENGINE=codex\nREVIEW_FALLBACK_ENGINE=claude\n"
        "REVIEW_CONCURRENCY=3\nMAX_DIFF_BYTES=5000\nREVIEW_DOCS_LEVEL=0\n"
    )

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.locations = Locations("user", root, root / "state", root / "checkouts")
        self.write_env(self.ENV)
        self.locations.repositories_file.write_text(
            '[{"slug": "owner/repo", "path": "' + str(root) + '"}]',
            encoding="utf-8",
        )
        for patcher in (
            patch.dict(os.environ, {}, clear=True),
            patch.object(config, "default_locations", return_value=self.locations),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_env(self, text: str) -> None:
        self.locations.env_file.write_text(text, encoding="utf-8")
        self.locations.env_file.chmod(0o600)

    def settings(self):
        with patch.dict(os.environ, {}, clear=True):
            return config.load_settings()

    def test_the_file_plans_the_reviews_env_did(self) -> None:
        before = plan_summary(self.settings())

        with patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(
                setup_wizard.write_reviews_file(self.locations, print), 0
            )
        said = [output.getvalue()]

        after = self.settings()
        self.assertEqual(after.reviews.source, self.locations.reviews_file)
        self.assertEqual(plan_summary(after), before)
        self.assertEqual(mode(self.locations.reviews_file), 0o600)
        text = self.locations.reviews_file.read_text(encoding="utf-8")
        self.assertIn(
            '{"engine": "kiro", "model": "claude-sonnet-5.5", "effort": "high"}', text
        )
        self.assertIn("REVIEW_ENGINE, REVIEW_MODEL", "\n".join(said))
        # `.env` keeps everything else, and its old self beside it.
        with patch.dict(os.environ, {}, clear=True):
            values = load_env_file(self.locations.env_file)
        self.assertEqual(values, {"GITHUB_REVIEWER_USERNAME": "reviewer"})
        backup = self.locations.config_directory / ".env.before-4.0.0"
        self.assertEqual(backup.read_text(encoding="utf-8"), self.ENV)
        self.assertEqual(mode(backup), 0o600)

    def test_a_reviews_file_read_from_elsewhere_is_refused(self) -> None:
        elsewhere = self.locations.config_directory / "other-reviews.json"
        elsewhere.write_text(
            (PACKAGE_ROOT / "reviews.example.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        self.write_env(self.ENV + f"REVIEWS_FILE={elsewhere}\n")

        with self.assertRaisesRegex(SetupError, "already reads its review types"):
            setup_wizard.write_reviews_file(self.locations, print)
        self.assertFalse(self.locations.reviews_file.exists())

    def test_with_nothing_to_move_it_points_to_setup(self) -> None:
        self.write_env("GITHUB_REVIEWER_USERNAME=reviewer\n")

        with self.assertRaisesRegex(ConfigError, "prwarden setup"):
            setup_wizard.write_reviews_file(self.locations, print)
        self.assertFalse(self.locations.reviews_file.exists())

    def test_an_existing_file_is_never_replaced(self) -> None:
        self.locations.reviews_file.write_text("{}", encoding="utf-8")

        with self.assertRaisesRegex(SetupError, "already exists"):
            setup_wizard.write_reviews_file(self.locations, print)
        self.assertEqual(
            self.locations.reviews_file.read_text(encoding="utf-8"), "{}"
        )

    def test_a_file_that_would_review_differently_is_not_written(self) -> None:
        with patch(
            "prwarden.reviews_file.plan_summary", side_effect=[["file"], ["env"]]
        ), self.assertRaisesRegex(ConfigError, "not plan the same reviews"):
            setup_wizard.write_reviews_file(self.locations, print)
        self.assertFalse(self.locations.reviews_file.exists())
        self.assertEqual(
            self.locations.env_file.read_text(encoding="utf-8"), self.ENV
        )
        self.assertEqual(
            list(self.locations.config_directory.glob(".env.before-*")), []
        )

    def test_a_custom_command_engine_moves_with_its_wrapper(self) -> None:
        self.write_env(
            "GITHUB_REVIEWER_USERNAME=reviewer\nREVIEW_ENGINE=command\n"
            'REVIEW_ENGINE_COMMAND=["/bin/review"]\n'
        )
        before = plan_summary(self.settings())

        setup_wizard.write_reviews_file(self.locations, lambda line: None)

        after = self.settings()
        self.assertEqual(plan_summary(after), before)
        # Resolved as every absolute command is: /bin is a link on some systems.
        self.assertEqual(
            after.review_engine_command, (os.path.realpath("/bin/review"),)
        )


class OpenInBrowserTests(unittest.TestCase):
    URL = "https://api.slack.com/apps?new_app=1"

    def opened_with(self, platform, environ, returncode=0):
        calls = []

        def run(command, **options):
            calls.append(command)
            return subprocess.CompletedProcess(command, returncode)

        opened = setup_wizard.open_in_browser(self.URL, platform, environ, run)
        return opened, calls

    def test_a_desktop_opens_the_page(self) -> None:
        self.assertEqual(
            self.opened_with("darwin", {}), (True, [["open", self.URL]])
        )
        self.assertEqual(
            self.opened_with("linux", {"WAYLAND_DISPLAY": "wayland-0"}),
            (True, [["xdg-open", self.URL]]),
        )

    def test_where_nobody_would_see_it_the_page_is_not_opened(self) -> None:
        # Over SSH it would open on the far machine's screen; on Linux without a
        # display a text browser could take over this terminal.
        self.assertEqual(self.opened_with("darwin", {"SSH_TTY": "/dev/x"}), (False, []))
        self.assertEqual(self.opened_with("linux", {}), (False, []))
        self.assertEqual(self.opened_with("win32", {}), (False, []))

    def test_a_browser_that_fails_reports_it(self) -> None:
        self.assertFalse(self.opened_with("darwin", {}, returncode=1)[0])

        def missing(command, **options):
            raise FileNotFoundError(command[0])

        self.assertFalse(
            setup_wizard.open_in_browser(self.URL, "linux", {"DISPLAY": ":0"}, missing)
        )


class ConnectSlackTests(unittest.TestCase):
    HOOK = "https://hooks.slack.com/services/T000/B000/XXXX"

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.locations = Locations(
            "user",
            self.root / "config",
            self.root / "state",
            self.root / "share" / "checkouts",
        )
        self.locations.config_directory.mkdir(parents=True)
        self.env = "AUTO_REVIEW_DRY_RUN=0\nGITHUB_REVIEWER_USERNAME=reviewer\n"
        self.locations.env_file.write_text(self.env, encoding="utf-8")
        self.locations.env_file.chmod(0o600)
        self.entries = [
            {"slug": "acme/app", "slack": False},
            {"slug": "owner/private", "github_account": "owner"},
        ]
        self.locations.repositories_file.write_text(
            json.dumps(self.entries), encoding="utf-8"
        )
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def connect(self, answers):
        prompter = ScriptedPrompter(answers)
        result = setup_wizard.connect_slack(prompter, self.locations)
        self.assertEqual(prompter.answers, [], "every scripted answer was asked for")
        return result, prompter

    def test_slack_joins_an_existing_configuration(self) -> None:
        with patch("prwarden.delivery.send_slack_message") as send:
            result, prompter = self.connect(["y", "y", self.HOOK, "1"])

        self.assertEqual(result, 0)
        send.assert_called_once()
        self.assertIn("reviewer", prompter.transcript[0])
        self.assertEqual(
            self.locations.env_file.read_text(encoding="utf-8"),
            f"{self.env}SLACK_WEBHOOK_URL={self.HOOK}\n",
        )
        self.assertEqual(mode(self.locations.env_file), 0o600)
        self.assertEqual(
            json.loads(self.locations.repositories_file.read_text()),
            [
                {"slug": "acme/app"},
                {"slug": "owner/private", "github_account": "owner", "slack": False},
            ],
        )
        for name in (".env", "repositories.json"):
            backups = list(
                self.locations.config_directory.glob(f"{name}.before-setup-*")
            )
            self.assertEqual(len(backups), 1, name)

    def test_declining_changes_nothing(self) -> None:
        before = self.locations.repositories_file.read_text(encoding="utf-8")

        result, prompter = self.connect(["n"])

        self.assertEqual(result, 0)
        self.assertEqual(self.locations.env_file.read_text(encoding="utf-8"), self.env)
        self.assertEqual(
            self.locations.repositories_file.read_text(encoding="utf-8"), before
        )
        self.assertEqual(
            list(self.locations.config_directory.glob("*.before-setup-*")), []
        )
        self.assertIn("Nothing changed.", prompter.transcript)

    def test_without_a_configuration_it_points_at_setup(self) -> None:
        self.locations.env_file.unlink()

        with self.assertRaisesRegex(SetupError, "run `prwarden setup` first"):
            self.connect([])


class JiraSetupTests(unittest.TestCase):
    """Jira is reached through acli, which keeps its own sign-in."""

    ACLI = "/opt/homebrew/bin/acli"

    def state(self, installed=True, signed_in=False):
        from prwarden import tools

        return ToolState(
            tools.JIRA_TOOL, self.ACLI if installed else None, "1.3", signed_in
        )

    def ask(self, answers, states, slugs=("acme/app", "acme/web")):
        prompter = ScriptedPrompter(answers)
        runs, inputs = [], []
        with patch(
            "prwarden.setup_wizard.tools.check", side_effect=list(states)
        ), patch(
            "prwarden.setup_wizard.open_in_browser", return_value=True
        ) as opened:
            result = setup_wizard.ask_jira(
                prompter,
                list(slugs),
                run=lambda command: runs.append(tuple(command)) or 0,
                run_with_input=lambda command, text: inputs.append(
                    (tuple(command), text)
                )
                or 0,
            )
        self.assertEqual(prompter.answers, [], "every scripted answer was asked for")
        return result, prompter, runs, inputs, opened

    def test_declining_leaves_jira_off_and_checks_nothing(self) -> None:
        result, _, runs, inputs, _ = self.ask(["n"], [])

        self.assertIsNone(result)
        self.assertEqual((runs, inputs), ([], []))

    def test_signing_in_with_the_browser(self) -> None:
        result, _, runs, inputs, _ = self.ask(
            ["y", "1", "app, web", "2"],
            [self.state(), self.state(signed_in=True)],
        )

        self.assertEqual(result, (["APP", "WEB"], ["acme/web"]))
        self.assertEqual(runs, [(self.ACLI, "jira", "auth", "login", "--web")])
        self.assertEqual(inputs, [])

    def test_signing_in_with_a_token_passes_it_only_on_standard_input(self) -> None:
        token = "ATATT3xFfGF0-token-value"
        result, prompter, runs, inputs, opened = self.ask(
            [
                "y",
                "2",
                "y",
                "https://Acme.atlassian.net/jira/software",
                "dev@example.com",
                token,
                "APP",
                "",
            ],
            [self.state(), self.state(signed_in=True)],
        )

        self.assertEqual(result, (["APP"], ["acme/app", "acme/web"]))
        opened.assert_called_once_with(setup_wizard.ATLASSIAN_TOKEN_PAGE)
        self.assertEqual(runs, [])
        command, text = inputs[0]
        self.assertEqual(
            command,
            (
                self.ACLI,
                "jira",
                "auth",
                "login",
                "--site",
                "acme.atlassian.net",
                "--email",
                "dev@example.com",
                "--token",
            ),
        )
        self.assertEqual(text, token + "\n")
        self.assertFalse(any(token in line for line in prompter.transcript))

    def test_a_site_that_is_not_jira_cloud_is_asked_for_again(self) -> None:
        result, prompter, _, inputs, _ = self.ask(
            ["y", "2", "n", "jira.example.com", ""],
            [self.state(), self.state()],
        )

        self.assertIsNone(result)
        self.assertEqual(inputs, [])
        self.assertIn("A Jira Cloud site ends in .atlassian.net.", prompter.transcript)
        self.assertTrue(
            any(
                setup_wizard.ATLASSIAN_TOKEN_PAGE in line
                for line in prompter.transcript
            )
        )

    def test_a_sign_in_that_did_not_take_leaves_jira_off(self) -> None:
        result, prompter, _, _, _ = self.ask(
            ["y", "1"], [self.state(), self.state()]
        )

        self.assertIsNone(result)
        self.assertTrue(
            any("still not signed in" in line for line in prompter.transcript)
        )

    def test_a_missing_acli_is_installed_with_homebrew_first(self) -> None:
        from prwarden import tools

        plan = tools.InstallPlan(
            ("/opt/homebrew/bin/brew", "install", "atlassian/acli/acli"),
            "brew install atlassian/acli/acli",
        )
        with patch("prwarden.setup_wizard.tools.install_plan", return_value=plan):
            result, _, runs, _, _ = self.ask(
                ["y", "y", "APP"],
                [self.state(installed=False), self.state(signed_in=True)],
                slugs=("acme/app",),
            )

        self.assertEqual(result, (["APP"], ["acme/app"]))
        self.assertEqual(runs, [plan.command])

    def test_a_project_key_jira_could_not_have_is_asked_for_again(self) -> None:
        result, prompter, _, _, _ = self.ask(
            ["y", "APP-1 web", "web"],
            [self.state(signed_in=True)],
            slugs=("acme/app",),
        )

        self.assertEqual(result, (["WEB"], ["acme/app"]))
        self.assertTrue(any("APP-1" in line for line in prompter.transcript))

    def test_the_projects_are_written_for_the_chosen_repositories_only(self) -> None:
        entries = [
            {"slug": "acme/app"},
            {"slug": "acme/web", "jira_projects": ["OLD"]},
            {"slug": "acme/lib", "jira_projects": ["LIB"]},
        ]

        setup_wizard.apply_jira(entries, ["APP", "WEB"], ["acme/app", "acme/web"])

        self.assertEqual(
            entries,
            [
                {"slug": "acme/app", "jira_projects": ["APP", "WEB"]},
                {"slug": "acme/web", "jira_projects": ["APP", "WEB"]},
                {"slug": "acme/lib", "jira_projects": ["LIB"]},
            ],
        )

    def test_setup_jira_connects_jira_alone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            locations = Locations(
                "user", root / "config", root / "state", root / "checkouts"
            )
            locations.config_directory.mkdir()
            locations.env_file.write_text("GITHUB_REVIEWER_USERNAME=reviewer\n")
            locations.env_file.chmod(0o600)
            locations.repositories_file.write_text(
                json.dumps([{"slug": "acme/app"}, {"slug": "acme/web"}])
            )
            prompter = ScriptedPrompter([])
            # setup reads the `.env` it was given, which exports its values.
            with patch.dict(os.environ), patch(
                "prwarden.setup_wizard.default_locations", return_value=locations
            ), patch(
                "prwarden.setup_wizard.ask_jira", return_value=(["APP"], ["acme/web"])
            ) as ask:
                result = setup_wizard.main(["--jira"], prompter)

            entries = json.loads(locations.repositories_file.read_text())
            backups = list(
                locations.config_directory.glob("repositories.json.before-setup-*")
            )
            env = locations.env_file.read_text()

        self.assertEqual(result, 0)
        ask.assert_called_once_with(prompter, ["acme/app", "acme/web"])
        self.assertEqual(
            entries,
            [{"slug": "acme/app"}, {"slug": "acme/web", "jira_projects": ["APP"]}],
        )
        self.assertEqual(len(backups), 1)
        # Jira needs no secret of PR Warden's own: acli keeps its sign-in.
        self.assertEqual(env, "GITHUB_REVIEWER_USERNAME=reviewer\n")
        self.assertIn(
            "Jira is on for 1 of 2 repositories, from the next run.",
            prompter.transcript,
        )


class MainTests(unittest.TestCase):
    def test_without_a_terminal_setup_refuses_rather_than_hanging(self) -> None:
        with patch("sys.stdin", io.StringIO()), patch(
            "sys.stderr", new_callable=io.StringIO
        ) as error:
            self.assertEqual(setup_wizard.main([]), 2)
        self.assertIn("run it in a terminal", error.getvalue())

    def test_prwarden_setup_reaches_the_wizard(self) -> None:
        import prwarden.cli as cli

        with patch("prwarden.setup_wizard.main", return_value=0) as entry:
            self.assertEqual(cli.main(["setup", "--import", "x"]), 0)

        entry.assert_called_once_with(["--import", "x"])

    def test_setup_reviews_needs_no_terminal(self) -> None:
        with patch("sys.stdin", io.StringIO()), patch(
            "prwarden.setup_wizard.write_reviews_file", return_value=0
        ) as write:
            self.assertEqual(setup_wizard.main(["--reviews"]), 0)

        write.assert_called_once()

    def test_setup_slack_connects_slack_alone(self) -> None:
        prompter = ScriptedPrompter([])
        connect = patch("prwarden.setup_wizard.connect_slack", return_value=0)
        interactive = patch("prwarden.setup_wizard.interactive")
        with connect as connect, interactive as interactive:
            self.assertEqual(setup_wizard.main(["--slack"], prompter), 0)

        connect.assert_called_once()
        interactive.assert_not_called()
        with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(
            SystemExit
        ):
            setup_wizard.main(["--slack", "--import", "x"], prompter)


class GoLiveTests(unittest.TestCase):
    def test_setup_an_agent_started_leaves_delivery_dry_and_installs_nothing(self):
        """Setup's answers can be typed by whatever runs it."""

        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text("AUTO_REVIEW_DRY_RUN=1\n", encoding="utf-8")
            locations = Locations(
                "user",
                Path(directory),
                Path(directory) / "state",
                Path(directory) / "checkouts",
            )
            prompter = ScriptedPrompter([])
            with patch(
                "prwarden.launcher.started_by_agent", return_value="Claude Code"
            ), patch("prwarden.setup_wizard.schedule.install") as install:
                setup_wizard.go_live(prompter, locations)

            self.assertIn("AUTO_REVIEW_DRY_RUN=1", env_file.read_text())
            install.assert_not_called()
            self.assertIn(
                "Claude Code started this setup, so live delivery stays off",
                "\n".join(prompter.transcript),
            )


if __name__ == "__main__":
    unittest.main()
