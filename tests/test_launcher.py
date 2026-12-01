"""What started PR Warden: a coding agent is recognised, and nothing is guessed."""

import os
import unittest
from unittest.mock import patch

from prwarden import launcher


def without_agent_variables() -> "dict[str, str]":
    names = {name for name, _ in launcher.AGENT_VARIABLES}
    return {key: value for key, value in os.environ.items() if key not in names}


class StartedByAgentTests(unittest.TestCase):
    def test_an_agent_is_named_by_the_variable_it_sets(self):
        for variables, expected in (
            ({"CODEX_SANDBOX": "seatbelt", "CODEX_THREAD_ID": "t"},
             "Codex, inside its sandbox"),
            ({"CODEX_THREAD_ID": "t"}, "Codex"),
            ({"CLAUDECODE": "1"}, "Claude Code"),
            # A KiroCrew bot ran dry reviews on 2026-12-01 with no agent CLI
            # among its ancestors.
            ({"KIROCREW_SPAWNED": "1", "KIRO_SESSION_ID": "s"}, "KiroCrew"),
            ({"KIRO_CHAT_CLI_BIN": "/bin/kiro"}, "Kiro"),
        ):
            with self.subTest(expected):
                with patch.dict(
                    os.environ, {**without_agent_variables(), **variables}, clear=True
                ), patch("prwarden.launcher._process") as process:
                    self.assertEqual(launcher.started_by_agent(), expected)
                process.assert_not_called()

    def test_an_agent_whose_variables_were_cleared_is_found_among_ancestors(self):
        """`env -i` clears the variables, not the process that ran the command."""

        tree = {
            100: (90, "zsh"),
            90: (80, "zsh"),
            80: (1, "codex"),
        }
        with patch.dict(os.environ, without_agent_variables(), clear=True), patch(
            "prwarden.launcher.os.getppid", return_value=100
        ), patch("prwarden.launcher._process", side_effect=tree.get):
            self.assertEqual(launcher.started_by_agent(), "Codex")

    def test_a_person_or_a_schedule_is_no_agent(self):
        tree = {100: (90, "zsh"), 90: (1, "Terminal")}
        with patch.dict(os.environ, without_agent_variables(), clear=True), patch(
            "prwarden.launcher.os.getppid", return_value=100
        ), patch("prwarden.launcher._process", side_effect=tree.get):
            self.assertIsNone(launcher.started_by_agent())
            self.assertEqual(launcher.describe_launcher(), "zsh")

    def test_an_unreadable_process_tree_says_nothing(self):
        with patch.dict(os.environ, without_agent_variables(), clear=True), patch(
            "prwarden.launcher._process", return_value=None
        ):
            self.assertIsNone(launcher.started_by_agent())
            self.assertIsNone(launcher.describe_launcher())

    def test_ps_output_is_read_as_parent_and_executable(self):
        class Done:
            stdout = "  4321 /Applications/Some App/bin/codex\n"

        with patch("prwarden.launcher.subprocess.run", return_value=Done()) as run:
            self.assertEqual(launcher._process(55), (4321, "codex"))
        self.assertEqual(run.call_args.args[0], ["ps", "-o", "ppid=,comm=", "-p", "55"])
        with patch("prwarden.launcher.subprocess.run", side_effect=OSError):
            self.assertIsNone(launcher._process(55))


if __name__ == "__main__":
    unittest.main()
