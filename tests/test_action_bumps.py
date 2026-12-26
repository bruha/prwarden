import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from prwarden import cli, github
from prwarden.action_bumps import (
    ActionBump,
    bump_doubt,
    parse_bumps,
    verified_workflow_bumps,
)
from prwarden.commands import CommandError
from prwarden.models import PullRequest, Repository

OLD = "ceec4e8419bb3c97ce96e9dda7738499ed5f869d"
NEW = "9938643fc0d849caeb9950072e7d54294e160eb2"
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
WORKFLOW = ".github/workflows/tests.yml"
REPOSITORY = Repository("tap", "owner/tap", Path("/tmp/tap"))
# Dependabot's own patch for one pinned action, as GitHub lists it.
PATCH = (
    "@@ -33,7 +33,7 @@ jobs:\n"
    "     steps:\n"
    "       - name: Set up Homebrew\n"
    "         id: set-up-homebrew\n"
    f"-        uses: Homebrew/actions/setup-homebrew@{OLD} # 2026.11.14.1\n"
    f"+        uses: Homebrew/actions/setup-homebrew@{NEW} # 2026.12.14.1\n"
    "         with:\n"
    "           token: ${{ secrets.GITHUB_TOKEN }}\n"
)
OTHER_PATCH = "@@ -1 +1 @@\n-a\n+b"
BUMP = ActionBump(
    action="Homebrew/actions/setup-homebrew",
    repository="Homebrew/actions",
    old_commit=OLD,
    new_commit=NEW,
    version="2026.12.14.1",
)


def changed(patch: str = PATCH, **overrides) -> dict:
    return {"filename": WORKFLOW, "status": "modified", "patch": patch, **overrides}


class ParseBumpsTests(unittest.TestCase):
    def test_a_pinned_action_moved_to_another_release_is_a_bump(self):
        self.assertEqual(parse_bumps(PATCH), (BUMP,))

    def test_a_list_item_and_several_bumps_in_one_hunk_are_read_in_order(self):
        patch = (
            "@@ -1,2 +1,2 @@\n"
            f"-      - uses: actions/checkout@{OLD} # v6.0.0\n"
            f"-      - uses: actions/setup-python@{OLD} # v7.0.0\n"
            f"+      - uses: actions/checkout@{NEW} # v6.0.1\n"
            f"+      - uses: actions/setup-python@{NEW} # v7.1.0\n"
        )

        bumps = parse_bumps(patch)

        self.assertEqual(
            [(bump.repository, bump.version) for bump in bumps],
            [("actions/checkout", "v6.0.1"), ("actions/setup-python", "v7.1.0")],
        )

    def test_anything_but_a_pinned_commit_and_its_version_is_refused(self):
        line = f"        uses: Homebrew/actions/setup-homebrew@{NEW} # 2026.12.14.1"
        old_line = f"        uses: Homebrew/actions/setup-homebrew@{OLD} # 2026.11.14.1"
        refused = {
            "another line changes too": PATCH.replace(
                "           token: ${{ secrets.GITHUB_TOKEN }}\n",
                "-          token: ${{ secrets.GITHUB_TOKEN }}\n"
                "+          token: ${{ secrets.OTHER }}\n",
            ),
            "another action": PATCH.replace(
                f"+        uses: Homebrew/actions/setup-homebrew@{NEW}",
                f"+        uses: attacker/actions/setup-homebrew@{NEW}",
            ),
            "a tag instead of a commit": PATCH.replace(
                f"@{NEW} # 2026.12.14.1", "@2026.12.14.1"
            ),
            "a short commit": PATCH.replace(NEW, NEW[:12]),
            "no version comment": PATCH.replace(f"@{NEW} # 2026.12.14.1", f"@{NEW}"),
            "a version that climbs out of the path": PATCH.replace(
                "# 2026.12.14.1", "# ../../pulls"
            ),
            "a quoted value": PATCH.replace(
                f"+{line}", f'+        uses: "Homebrew/actions/setup-homebrew@{NEW}"'
            ),
            "a moved line": PATCH.replace(f"+{line}", f"+  {line}"),
            "a line added alone": PATCH.replace(f"-{old_line}\n", ""),
            "a local action": PATCH.replace(
                "Homebrew/actions/setup-homebrew", "./.github/actions/setup"
            ),
            "no change at all": "@@ -1 +1 @@\n context\n",
        }
        for name, patch in refused.items():
            with self.subTest(name):
                self.assertIsNone(parse_bumps(patch))


class FakeGitHub:
    """Answers the three questions a bump is checked against, as GitHub would."""

    def __init__(self, tagged=NEW, status="ahead", first_seen=NOW - timedelta(days=15)):
        self.tagged = tagged
        self.status = status
        self.first_seen = first_seen
        self.calls = []

    def patches(self):
        return (
            patch("prwarden.action_bumps.action_tag_commit", side_effect=self.tag),
            patch("prwarden.action_bumps.commit_comparison", side_effect=self.compare),
            patch(
                "prwarden.action_bumps.earliest_check_suite", side_effect=self.seen
            ),
        )

    def tag(self, repository, action_repository, tag):
        self.calls.append(("tag", action_repository, tag))
        if isinstance(self.tagged, Exception):
            raise self.tagged
        return self.tagged

    def compare(self, repository, action_repository, base, head):
        self.calls.append(("compare", action_repository, base, head))
        return self.status

    def seen(self, repository, action_repository, commit):
        self.calls.append(("seen", action_repository, commit))
        return self.first_seen


def doubt(github: FakeGitHub, bump: ActionBump = BUMP):
    first, second, third = github.patches()
    with first, second, third:
        return bump_doubt(REPOSITORY, bump, NOW)


class BumpDoubtTests(unittest.TestCase):
    def test_a_release_its_own_tag_names_newer_and_older_than_a_week_holds(self):
        github = FakeGitHub()

        self.assertIsNone(doubt(github))
        self.assertEqual(
            github.calls,
            [
                ("tag", "Homebrew/actions", "2026.12.14.1"),
                ("compare", "Homebrew/actions", OLD, NEW),
                ("seen", "Homebrew/actions", NEW),
            ],
        )

    def test_each_rule_the_release_breaks_is_named(self):
        cases = {
            "names ffffffffffff, not the pinned": FakeGitHub(tagged="f" * 40),
            "is behind": FakeGitHub(status="behind"),
            "is diverged": FakeGitHub(status="diverged"),
            "is identical": FakeGitHub(status="identical"),
            "in Homebrew/actions 2 days ago": FakeGitHub(
                first_seen=NOW - timedelta(days=2)
            ),
            "holds no check suite": FakeGitHub(first_seen=None),
            "could not check": FakeGitHub(tagged=CommandError("not found")),
        }
        for expected, github in cases.items():
            with self.subTest(expected):
                self.assertIn(expected, doubt(github))


class VerifiedWorkflowBumpsTests(unittest.TestCase):
    def verify(self, files, author="app/dependabot", author_is_bot=True, **github):
        fake = FakeGitHub(**github)
        first, second, third = fake.patches()
        with first, second, third:
            result = verified_workflow_bumps(
                REPOSITORY, author, author_is_bot, files, NOW
            )
        return result, fake

    def test_dependabots_verified_bump_needs_no_sign_off(self):
        (verified, held), _ = self.verify([changed()])

        self.assertEqual(list(verified), [WORKFLOW])
        self.assertIn(
            "Homebrew/actions/setup-homebrew to 2026.12.14.1", verified[WORKFLOW]
        )
        self.assertEqual(held, {})

    def test_only_dependabot_as_github_names_it_is_trusted_to_open_one(self):
        for author, is_bot in (
            ("someone", False),
            ("dependabot", False),
            ("app/dependabot", False),
            ("app/renovate", True),
        ):
            with self.subTest(author=author, is_bot=is_bot):
                (verified, held), fake = self.verify(
                    [changed()], author=author, author_is_bot=is_bot
                )
                self.assertEqual((verified, held), ({}, {}))
                self.assertEqual(fake.calls, [])

    def test_a_file_that_is_not_only_bumps_is_held_and_says_why(self):
        cases = {
            "added": changed(status="added"),
            "renamed": changed(status="renamed", previous_filename="x.yml"),
            "no patch": changed(patch=None),
            "more than bumps": changed(PATCH + "+  extra: true\n"),
        }
        for name, file_data in cases.items():
            with self.subTest(name):
                (verified, held), _ = self.verify([file_data])
                self.assertEqual(verified, {})
                self.assertIn(WORKFLOW, held)

    def test_a_bump_that_fails_a_check_holds_its_file(self):
        (verified, held), _ = self.verify([changed()], status="diverged")

        self.assertEqual(verified, {})
        self.assertIn("diverged", held[WORKFLOW])

    def test_files_outside_the_workflows_are_left_to_the_review(self):
        (verified, held), fake = self.verify(
            [{"filename": "README.md", "status": "modified", "patch": OTHER_PATCH}]
        )

        self.assertEqual((verified, held), ({}, {}))
        self.assertEqual(fake.calls, [])


class PolicyChangeTests(unittest.TestCase):
    """The hold on a review-policy change lifts only for the verified file."""

    def policy(self, files, author="app/dependabot", author_is_bot=True, **github):
        fake = FakeGitHub(**github)
        first, second, third = fake.patches()
        pull_request = PullRequest(
            31, "bump", "", author, "head", "url", base_ref="main"
        )
        with first, second, third, patch(
            "prwarden.action_bumps.datetime"
        ) as clock, patch("sys.stdout", new_callable=io.StringIO) as output:
            clock.now.return_value = NOW
            changes = cli._review_policy_changes(
                REPOSITORY, pull_request, files, None, author_is_bot=author_is_bot
            )
        return changes, output.getvalue()

    def test_a_verified_bump_lifts_the_hold_and_says_so(self):
        changes, terminal = self.policy([changed()])

        self.assertEqual(changes, ())
        self.assertIn(f"{WORKFLOW} only moves", terminal)
        self.assertIn("needs no sign-off", terminal)

    def test_another_policy_file_in_the_same_change_still_holds(self):
        changes, _ = self.policy(
            [
                changed(),
                {"filename": "CODEOWNERS", "status": "modified", "patch": OTHER_PATCH},
            ]
        )

        self.assertEqual(changes, ("CODEOWNERS",))

    def test_a_person_s_bump_still_needs_a_sign_off(self):
        changes, terminal = self.policy(
            [changed()], author="someone", author_is_bot=False
        )

        self.assertEqual(changes, (WORKFLOW,))
        self.assertNotIn("sign-off", terminal)

    def test_a_bump_that_cannot_be_verified_holds_and_says_why(self):
        changes, terminal = self.policy([changed()], first_seen=NOW - timedelta(days=1))

        self.assertEqual(changes, (WORKFLOW,))
        self.assertIn(f"{WORKFLOW} still needs a sign-off", terminal)
        self.assertIn("1 day ago", terminal)


class GitHubLookupTests(unittest.TestCase):
    """What the checks rest on is read from GitHub with no room for a guess."""

    def test_an_annotated_tag_is_followed_to_the_commit_it_names(self):
        answers = [
            json.dumps({"object": {"type": "tag", "sha": "t" * 40}}),
            json.dumps({"object": {"type": "commit", "sha": NEW}}),
        ]
        with patch("prwarden.github.run_cmd", side_effect=answers) as run:
            commit = github.action_tag_commit(
                REPOSITORY, "Homebrew/actions", "2026.12.14.1"
            )

        self.assertEqual(commit, NEW)
        self.assertEqual(
            [call.args[0][-1] for call in run.call_args_list],
            [
                "repos/Homebrew/actions/git/ref/tags/2026.12.14.1",
                f"repos/Homebrew/actions/git/tags/{'t' * 40}",
            ],
        )

    def test_a_tag_github_answers_with_a_list_of_prefixes_names_nothing(self):
        listed = json.dumps([{"object": {"type": "commit", "sha": NEW}}])
        with patch("prwarden.github.run_cmd", return_value=listed):
            with self.assertRaisesRegex(CommandError, "did not say which commit"):
                github.action_tag_commit(REPOSITORY, "Homebrew/actions", "2026")

    def test_an_unknown_comparison_is_an_error_rather_than_a_status(self):
        with patch("prwarden.github.run_cmd", return_value="ahead\n"):
            self.assertEqual(
                github.commit_comparison(REPOSITORY, "Homebrew/actions", OLD, NEW),
                "ahead",
            )
        with patch("prwarden.github.run_cmd", return_value="null\n"):
            with self.assertRaises(CommandError):
                github.commit_comparison(REPOSITORY, "Homebrew/actions", OLD, NEW)

    def test_the_earliest_check_suite_of_every_page_dates_the_commit(self):
        pages = json.dumps(
            [
                {"check_suites": [{"created_at": "2026-12-11T08:25:09Z"}]},
                {"check_suites": [{"created_at": "2026-12-11T08:25:08Z"}, {}]},
            ]
        )
        with patch("prwarden.github.run_cmd", return_value=pages):
            first = github.earliest_check_suite(REPOSITORY, "Homebrew/actions", NEW)
        with patch("prwarden.github.run_cmd", return_value="[]"):
            none = github.earliest_check_suite(REPOSITORY, "Homebrew/actions", NEW)

        self.assertEqual(first, datetime(2026, 12, 11, 8, 25, 8, tzinfo=timezone.utc))
        self.assertIsNone(none)


if __name__ == "__main__":
    unittest.main()
