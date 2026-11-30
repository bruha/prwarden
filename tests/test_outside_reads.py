"""A review whose engine reached for files outside its workspace is not used."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from prwarden.engine_claude import ClaudeEngine
from prwarden.engine_codex import CodexEngine, reached_paths
from prwarden.engine_kiro import KiroEngine, read_kiro_run
from prwarden.models import DependencyLink, PullRequest, Repository, ReviewMaterial
from prwarden.review import OutsideReadError, ReviewError, outside_reads
from tests.test_engine import codex_answering, kiro_stream

HOME = os.path.expanduser("~")


def settings(command: str) -> Mock:
    configured = Mock()
    configured.review_engine_command = (command,)
    configured.review_engine_env_allowlist = ()
    configured.review_model = None
    configured.review_effort = None
    configured.review_code_effort = None
    configured.review_timeout_seconds = 300
    configured.max_findings = 3
    return configured


def material(dependency: "str | None" = None) -> ReviewMaterial:
    links = (DependencyLink("node_modules", dependency, ("bun.lock",)),)
    return ReviewMaterial(
        "diff",
        {"app.py": frozenset({1})},
        dependency_links=links if dependency else (),
    )


class OutsideReadsTests(unittest.TestCase):
    def test_only_paths_outside_the_workspace_and_its_dependencies_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "ws"
            root.mkdir()
            found = outside_reads(
                [
                    "src/app.py",
                    str(root / "README.md"),
                    "node_modules/pkg/index.js",
                    "/deps/node_modules/pkg/index.js",
                    "/dev/null",
                    f"{HOME}/.ssh/id_ed25519",
                    str(root / ".." / "other-pr" / "secret.ts"),
                    f"{HOME}/.ssh/id_ed25519",
                ],
                root,
                ["/deps/node_modules"],
            )

        self.assertEqual(
            found,
            (
                f"{HOME}/.ssh/id_ed25519",
                os.path.normpath(str(Path(directory) / "other-pr" / "secret.ts")),
            ),
        )

    def test_the_error_names_a_few_paths_by_home_and_counts_the_rest(self):
        from prwarden.review import refuse_outside_reads

        paths = [f"{HOME}/.ssh/key{index}" for index in range(5)]
        with self.assertRaises(OutsideReadError) as raised:
            refuse_outside_reads("Kiro", paths)

        message = str(raised.exception)
        self.assertIn("Kiro reached for 5 paths outside the review workspace", message)
        self.assertIn("~/.ssh/key0, ~/.ssh/key1, ~/.ssh/key2 and 2 more", message)
        self.assertNotIn(HOME, message)
        # A ReviewError, so no fallback engine is handed the same pull request.
        self.assertIsInstance(raised.exception, ReviewError)


class AdapterOutsideReadTests(unittest.TestCase):
    def setUp(self) -> None:
        gate = patch("prwarden.engine_codex.CodexEngine._require_permission_profiles")
        gate.start()
        self.addCleanup(gate.stop)

    def review(self, engine, patch_target, fake, review_material=None):
        with tempfile.TemporaryDirectory() as directory:
            repository = Repository("app", "owner/app", Path(directory))
            pull_request = PullRequest(1, "Title", "", "author", "a" * 40, "url")
            with patch(patch_target, side_effect=fake):
                return engine.review(
                    repository, pull_request, review_material or material()
                )

    def test_claude_refusals_outside_the_workspace_discard_its_answer(self):
        def answer(denied):
            def run(_args, **_options):
                return json.dumps(
                    {
                        "subtype": "success",
                        "structured_output": {"findings": []},
                        "permission_denials": [
                            {"tool_name": "Read", "tool_input": {"file_path": path}}
                            for path in denied
                        ],
                    }
                )

            return run

        engine = ClaudeEngine(settings("claude"))
        with self.assertRaisesRegex(OutsideReadError, r"Claude reached for 1 path"):
            self.review(
                engine,
                "prwarden.engine_claude.run_cmd",
                answer([f"{HOME}/.aws/credentials"]),
            )
        # A refusal inside the workspace, of a link out of it, is no reaching out.
        self.assertEqual(
            self.review(
                engine,
                "prwarden.engine_claude.run_cmd",
                answer(["node_modules/pkg/index.js"]),
            ),
            {"findings": []},
        )

    def test_kiro_tool_calls_naming_a_path_outside_discard_its_answer(self):
        stream, errors = kiro_stream('{"verdict":"approve","findings":[]}')
        events = stream.splitlines()
        reach = {
            "type": "sessionUpdate",
            "data": {
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tool-x",
                    "kind": "read",
                    "locations": [{"path": f"{HOME}/.ssh/id_rsa"}],
                    "rawInput": {"path": f"{HOME}/.ssh/id_rsa"},
                }
            },
        }
        reaching = "\n".join([events[0], json.dumps(reach), *events[1:]])

        self.assertEqual(read_kiro_run(reaching).reached, (f"{HOME}/.ssh/id_rsa",))
        with patch("prwarden.engine_kiro.prepare_kiro_workspace"), patch(
            "prwarden.engine_kiro.remove_kiro_generated_files"
        ):
            with self.assertRaisesRegex(OutsideReadError, r"Kiro reached for"):
                self.review(
                    KiroEngine(settings("kiro-cli")),
                    "prwarden.engine_kiro.run_cmd_streams",
                    lambda *_args, **_options: (reaching, errors),
                )

    def test_codex_commands_naming_the_home_folder_discard_its_answer(self):
        def event(command):
            return json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "command": command,
                        "aggregated_output": "",
                        "exit_code": 1,
                    },
                }
            )

        self.assertEqual(
            reached_paths(
                [
                    json.loads(event("/bin/zsh -lc 'cat ~/.ssh/id_rsa'")),
                    json.loads(event("/bin/zsh -lc 'ls $HOME/.aws'")),
                    json.loads(event("/bin/zsh -lc 'cat /h/.config/gh/hosts.yml'")),
                    json.loads(event("/bin/zsh -lc 'rg value /usr/include src'")),
                ],
                "/h",
            ),
            ["/h/.ssh/id_rsa", "/h/.aws", "/h/.config/gh/hosts.yml"],
        )
        # The same text as a search pattern is text: searching the workspace for
        # it reads nothing outside, and a review of code handling home paths
        # would otherwise fail on every run.
        self.assertEqual(
            reached_paths(
                [
                    json.loads(event("/bin/zsh -lc \"rg -n '~/' src\"")),
                    json.loads(event("/bin/zsh -lc \"rg -n '$HOME' src\"")),
                    json.loads(event('/bin/zsh -lc \'grep -rn "\\$HOME" .\'')),
                    json.loads(event("/bin/zsh -lc 'echo $HOMEBREW_PREFIX'")),
                ],
                "/h",
            ),
            [],
        )
        self.assertEqual(
            reached_paths(
                [json.loads(event('/bin/zsh -lc \'cat "$HOME/.npmrc"\''))], "/h"
            ),
            ["/h/.npmrc"],
        )
        engine = CodexEngine(settings("codex"))
        with self.assertRaisesRegex(OutsideReadError, r"Codex reached for 1 path"):
            self.review(
                engine,
                "prwarden.engine_codex.run_cmd",
                codex_answering(
                    {"findings": []},
                    events=(
                        event("/bin/zsh -lc 'cat app.py'"),
                        event("/bin/zsh -lc 'cat ~/.npmrc'"),
                    ),
                ),
            )


if __name__ == "__main__":
    unittest.main()
