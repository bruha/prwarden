"""The audit: what the reviewer posted on GitHub against what PR Warden recorded."""

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from prwarden import audit, github
from prwarden.commands import CommandError
from prwarden.models import Repository
from tests.test_slack_scope import settings_for

NOW = datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)
SINCE = NOW - timedelta(hours=24)
HEAD = "020e6cda00dc" + "0" * 28
RECENT = (NOW - timedelta(hours=2)).isoformat()
OLD = (NOW - timedelta(days=3)).isoformat()


def lgtm(comment_id: str, head: str = HEAD) -> dict:
    return {
        "id": comment_id,
        "number": 7,
        "body": f"## LGTM\n\nAI review found nothing at `{head[:12]}`.\n"
        + github.LGTM_COMMENT_MARKER,
        "created": RECENT,
        "url": f"https://github.com/owner/app/pull/7#issuecomment-{comment_id}",
    }


def approval(review_id: str, commit: str = HEAD, body: str = "") -> dict:
    return {
        "id": review_id,
        "number": 7,
        "state": "APPROVED",
        "commit": commit,
        "body": body,
        "marked": False,
        "created": RECENT,
        "url": None,
    }


def never_asked(*_args):
    raise AssertionError("asked GitHub about a post the window already holds")


class RecordedPostsTests(unittest.TestCase):
    def test_every_github_post_the_state_and_history_record_is_read_once(self):
        records = {
            f"owner/app#7#{HEAD}#github": {
                "status": "delivered",
                "receipt_id": "11",
                "updated_at": RECENT,
            },
            # An uncertain delivery has no receipt: its write gave back no ID.
            f"owner/app#7#{HEAD}#github-own:waiting": {
                "status": "delivery_uncertain",
                "error": "timed out",
                "inline": True,
                "updated_at": RECENT,
            },
            "owner/app#7#docs": {
                "status": "delivered",
                "receipt_id": "13",
                "updated_at": RECENT,
            },
            # Nothing on GitHub: Slack, the receipt of a review already there, a
            # failure, and a notice kept by pull request.
            f"owner/app#8#{HEAD}#slack": {
                "status": "delivered",
                "receipt_id": "http-200",
            },
            f"owner/app#9#{HEAD}#github": {
                "status": "delivered",
                "receipt_id": "existing-github-review",
            },
            f"owner/app#10#{HEAD}#github": {"status": "failed", "receipt_id": "14"},
            "owner/app#11#oversized": {"status": "oversized_notified"},
        }
        entries = [
            # The documentation level posted earlier under the same key.
            {
                "repository": "owner/app",
                "pull_request": 7,
                "destination": "github",
                "recorded_at": OLD,
                "docs": {"status": "delivered", "receipt": "10"},
                "code": {"status": "delivered", "receipt": "11"},
            },
            {
                "repository": "owner/app",
                "pull_request": 8,
                "destination": "slack",
                "recorded_at": OLD,
                "code": {"status": "delivered", "receipt": "http-200"},
            },
        ]

        found = audit.recorded_posts(records, entries)

        self.assertEqual(
            sorted(
                (item.number, item.receipt or "", item.what, item.head)
                for item in found
            ),
            [
                (7, "", "waiting note", HEAD),
                (7, "10", "documentation notes", None),
                (7, "11", "code review", HEAD),
                (7, "13", "documentation notes", None),
            ],
        )
        # The state's record of a post comes first, with its latest status.
        self.assertEqual(
            [item.updated_at for item in found if item.receipt == "11"],
            [datetime.fromisoformat(RECENT)],
        )


class AuditRepositoryTests(unittest.TestCase):
    repository = Repository("app", "owner/app")

    def recorded(
        self,
        receipt,
        status="delivered",
        updated=RECENT,
        review=False,
        what="code review",
        destination="github",
    ):
        return audit.Recorded(
            "owner/app",
            7,
            receipt,
            what,
            status,
            datetime.fromisoformat(updated),
            review,
            HEAD,
            destination,
        )

    def run_audit(self, posts, recorded=(), exists=never_asked, repository=None):
        return audit.audit_repository(
            repository or self.repository,
            "reviewer",
            {"reviews": [], "comments": [], **posts},
            list(recorded),
            SINCE,
            exists,
        )

    def test_an_lgtm_with_no_record_is_reported_beside_its_duplicate(self):
        """A run with its own state file posted the same LGTM on one head twice."""

        found = self.run_audit(
            {"comments": [lgtm("1"), lgtm("2")]}, [self.recorded("1")]
        )

        self.assertEqual(
            [(item.kind, item.number) for item in found],
            [(audit.UNRECORDED, 7), (audit.DUPLICATE, 7)],
        )
        self.assertIn("LGTM by reviewer", found[0].text)
        self.assertTrue(found[0].url.endswith("issuecomment-2"))
        self.assertEqual(
            found[1].text, "2 LGTM comments for head 020e6cda00dc by reviewer"
        )

    def test_two_approvals_of_one_commit_are_a_duplicate(self):
        found = self.run_audit(
            {"reviews": [approval("5"), approval("6"), approval("8", "f" * 40)]},
            [self.recorded("5"), self.recorded("6"), self.recorded("8")],
        )

        self.assertEqual([item.kind for item in found], [audit.DUPLICATE])
        self.assertIn("2 approvals of commit 020e6cda00dc", found[0].text)

    def test_a_persons_own_approvals_and_comments_are_theirs(self):
        """A repository read as its own account is a person's, posting by hand."""

        person = replace(self.repository, github_account="owner")
        found = self.run_audit(
            {
                "reviews": [approval("5")],
                "comments": [
                    {"id": "9", "number": 7, "body": "Thanks!", "created": RECENT}
                ],
            },
            repository=person,
        )
        self.assertEqual(found, [])

        # The reviewer's own approval with no record is reported; a signed-off
        # one is PR Warden's even on a person's account.
        self.assertEqual(
            [item.kind for item in self.run_audit({"reviews": [approval("5")]})],
            [audit.UNRECORDED],
        )
        signed = approval("6", body="ok\n" + github.APPROVAL_COMMENT_MARKER)
        self.assertEqual(
            [
                item.kind
                for item in self.run_audit({"reviews": [signed]}, repository=person)
            ],
            [audit.UNRECORDED],
        )

    def test_a_recorded_post_is_looked_up_and_its_absence_reported(self):
        asked = []

        def exists(repository, number, receipt, review):
            asked.append((number, receipt, review))
            return receipt == "22"

        found = self.run_audit(
            {},
            [
                self.recorded("21", review=True),
                self.recorded("22", review=None),
                # Recorded before the window: not this audit's to check.
                self.recorded("24", updated=OLD),
            ],
            exists,
        )

        self.assertEqual(asked, [(7, "21", True), (7, "22", None)])
        self.assertEqual([item.kind for item in found], [audit.MISSING])
        self.assertIn("(21) is no longer on GitHub", found[0].text)

    def test_an_uncertain_delivery_is_matched_to_the_post_it_made(self):
        """An uncertain delivery has no receipt, so it is matched by pull request,
        head, kind, and time; the post it made then counts as recorded."""

        written = (datetime.fromisoformat(RECENT) + timedelta(minutes=2)).isoformat()
        own = dict(status="delivery_uncertain", updated=written, review=None)
        found = self.run_audit(
            {"comments": [lgtm("31")], "reviews": [approval("32")]},
            [
                self.recorded(None, destination="github-own", **own),
                # An approval of another head, and design notes, never posted.
                replace(
                    self.recorded(None, status="delivery_uncertain", updated=written),
                    head="f" * 40,
                ),
                self.recorded(None, what="design notes", **own),
            ],
        )

        self.assertEqual(
            [(item.kind, item.text.split(" recorded")[0]) for item in found],
            [
                (audit.UNCERTAIN_POSTED, "code review"),
                (audit.UNCERTAIN_NOT_POSTED, "code review"),
                (audit.UNCERTAIN_NOT_POSTED, "design notes"),
                # The approval of HEAD matched no uncertain record of its head.
                (audit.UNRECORDED, found[3].text),
            ],
        )
        self.assertTrue(found[3].text.startswith("approval by reviewer"))
        self.assertTrue(found[0].url.endswith("issuecomment-31"))

    def test_an_uncertain_delivery_says_when_it_was_recorded(self):
        """Every uncertain line read "recorded as uncertain on at an unknown time":
        the record's time is already a datetime, which the formatter took for a
        missing one, so the operator could not tell which attempt it was."""

        found = self.run_audit(
            {},
            [
                self.recorded(
                    None,
                    status="delivery_uncertain",
                    updated="2026-12-04T07:15:00+01:00",
                )
            ],
        )

        self.assertEqual([item.kind for item in found], [audit.UNCERTAIN_NOT_POSTED])
        self.assertEqual(
            found[0].text,
            "code review recorded as uncertain on 2026-12-04 06:15 UTC did not post",
        )

    def test_a_post_long_before_an_uncertain_record_is_not_its_post(self):
        later = (datetime.fromisoformat(RECENT) + timedelta(hours=1)).isoformat()
        found = self.run_audit(
            {"comments": [lgtm("41")]},
            [
                self.recorded(
                    None,
                    status="delivery_uncertain",
                    updated=later,
                    destination="github-own",
                )
            ],
        )
        self.assertEqual(
            [item.kind for item in found],
            [audit.UNCERTAIN_NOT_POSTED, audit.UNRECORDED],
        )


    def test_a_post_another_record_holds_is_not_an_uncertain_deliverys(self):
        """The documentation level can post twice; a failed second write is not
        the first, delivered note."""

        written = (datetime.fromisoformat(RECENT) + timedelta(minutes=2)).isoformat()
        docs = {
            "id": "51",
            "number": 7,
            "body": "notes\n" + github.DOCS_COMMENT_MARKER,
            "created": RECENT,
        }
        found = self.run_audit(
            {"comments": [docs]},
            [
                self.recorded("51", what="documentation notes"),
                self.recorded(
                    None,
                    status="delivery_uncertain",
                    updated=written,
                    what="documentation notes",
                ),
            ],
        )
        self.assertEqual([item.kind for item in found], [audit.UNCERTAIN_NOT_POSTED])

    def test_a_post_just_before_the_window_is_found_and_an_unread_one_unknown(self):
        just_before = (SINCE - timedelta(minutes=3)).isoformat()
        written = (SINCE + timedelta(minutes=2)).isoformat()
        uncertain = self.recorded(
            None, status="delivery_uncertain", updated=written, destination="github-own"
        )
        early = {**lgtm("61"), "created": just_before}

        found = self.run_audit({"comments": [early]}, [uncertain])
        # Its post, and not a post with no record, since it is before the window.
        self.assertEqual([item.kind for item in found], [audit.UNCERTAIN_POSTED])

        found = self.run_audit({"truncated": True}, [uncertain])
        self.assertEqual([item.kind for item in found], [audit.UNCERTAIN_UNKNOWN])


class RunAuditTests(unittest.TestCase):
    def test_a_repository_that_cannot_be_read_is_reported_and_the_rest_audited(self):
        first = Repository("app", "owner/app")
        second = Repository("other", "owner/other", github_account="owner")
        settings = replace(
            settings_for(tempfile.gettempdir(), first), repositories=[first, second]
        )
        accounts = []

        def read(repository, account, since):
            accounts.append(account)
            # Read from a little before, for an uncertain delivery's post.
            self.assertEqual(since, SINCE - audit.UNCERTAIN_BEFORE)
            if repository is first:
                raise CommandError("HTTP 502")
            return {"reviews": [], "comments": [lgtm("1")], "truncated": True}

        windows = {"owner/app": SINCE, "owner/other": SINCE}
        result = audit.run_audit(
            settings, {}, [], windows, read=read, exists=never_asked
        )

        self.assertEqual(accounts, ["reviewer", "owner"])
        self.assertEqual(result.errors, ("owner/app: HTTP 502",))
        self.assertEqual(
            [item.repository for item in result.discrepancies], ["owner/other"]
        )
        self.assertEqual(result.truncated, ("owner/other",))
        # Neither was read whole, so neither window may move on.
        self.assertEqual(result.read, ())
        self.assertFalse(result.complete)
        lines = audit.render(result, "reviewer")
        self.assertIn("  could not read owner/app: HTTP 502", lines)


class SlackMessageTests(unittest.TestCase):
    def test_a_repository_kept_out_of_slack_is_counted_never_named(self):
        shown = Repository("app", "owner/app")
        hidden = Repository("secret", "private-org/secret", slack=False)
        result = audit.AuditResult(
            SINCE,
            (
                audit.Discrepancy("owner/app", 7, audit.DUPLICATE, "2 LGTM comments"),
                audit.Discrepancy("private-org/secret", 3, audit.UNRECORDED, "LGTM"),
            ),
            ("private-org/secret: HTTP 502",),
            (),
        )

        message = audit.slack_message(result, "reviewer", [shown, hidden])

        self.assertIn("owner/app#7: 2 LGTM comments", message)
        self.assertNotIn("private-org", message)
        self.assertNotIn("secret", message)
        self.assertIn("and 2 more in repositories kept out of Slack", message)

    def test_nothing_to_say_sends_nothing(self):
        result = audit.AuditResult(SINCE, (), (), ())
        self.assertIsNone(audit.slack_message(result, "reviewer", []))

    def test_an_incomplete_audit_says_so_and_a_long_one_is_bounded(self):
        shown = Repository("app", "owner/app")
        hidden = Repository("secret", "private-org/secret", slack=False)
        truncated = audit.AuditResult(
            SINCE, (), (), ("owner/app", "private-org/secret"), unreadable_history=2
        )

        message = audit.slack_message(truncated, "reviewer", [shown, hidden])

        self.assertIn("owner/app: more was posted than one audit reads", message)
        self.assertIn("2 lines of the review history could not be read", message)
        self.assertIn("and 1 more in repositories kept out of Slack", message)
        self.assertNotIn("private-org", message)
        self.assertFalse(truncated.complete)

        many = audit.AuditResult(
            SINCE,
            tuple(
                audit.Discrepancy("owner/app", number, audit.UNRECORDED, "x" * 900)
                for number in range(40)
            ),
            (),
            (),
        )
        message = audit.slack_message(many, "reviewer", [shown])
        self.assertEqual(message.count("\n• owner/app#"), audit.MAX_SLACK_ITEMS)
        self.assertIn("• and 25 more; `prwarden audit`", message)
        self.assertLess(len(message), 6000)


class DailyAuditTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = settings_for(
            self.directory.name,
            Repository("app", "owner/app"),
            webhook="https://hooks.example.invalid/x",
        )
        self.path = Path(self.directory.name) / audit.AUDIT_FILE_NAME

    def test_each_repository_reads_from_its_last_audit_at_most_a_week_back(self):
        slug = "owner/app"
        self.assertEqual(
            audit.due_windows(self.settings, NOW), {slug: NOW - timedelta(hours=24)}
        )
        for last, expected in (
            (NOW - timedelta(hours=3), {}),
            (NOW - timedelta(hours=64), {slug: NOW - timedelta(hours=64)}),
            (NOW - timedelta(days=30), {slug: NOW - timedelta(days=7)}),
        ):
            with self.subTest(last=last):
                audit.record_audit(self.settings, [slug], last)
                self.assertEqual(audit.due_windows(self.settings, NOW), expected)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.path.write_text("not json", encoding="utf-8")
        self.assertEqual(
            audit.due_windows(self.settings, NOW), {slug: NOW - timedelta(hours=24)}
        )

    def test_a_repository_not_read_whole_is_read_again_from_the_same_place(self):
        """A failed read once moved the window past the posts it missed."""

        last = NOW - timedelta(hours=30)
        audit.record_audit(self.settings, ["owner/app"], last)
        failed = audit.AuditResult(last, (), ("owner/app: HTTP 502",), ())
        with patch("prwarden.audit.run_audit", return_value=failed), patch(
            "prwarden.audit.send_slack_message"
        ) as send:
            audit.daily_audit(self.settings, {}, NOW, lambda _line: None)

        self.assertEqual(audit.due_windows(self.settings, NOW), {"owner/app": last})
        self.assertIn("could not read owner/app: HTTP 502", send.call_args.args[1])

    def test_what_it_found_goes_to_slack_and_the_window_moves_on(self):
        result = audit.AuditResult(
            SINCE,
            (audit.Discrepancy("owner/app", 7, audit.DUPLICATE, "2 LGTM comments"),),
            (),
            (),
            ("owner/app",),
        )
        printed = []
        with patch("prwarden.audit.run_audit", return_value=result) as run, patch(
            "prwarden.audit.send_slack_message"
        ) as send:
            audit.daily_audit(self.settings, {}, NOW, printed.append)
            # Audited already today: neither read nor sent again.
            later = NOW + timedelta(hours=4)
            audit.daily_audit(self.settings, {}, later, printed.append)

        run.assert_called_once()
        send.assert_called_once()
        self.assertIn("owner/app#7: 2 LGTM comments", send.call_args.args[1])
        self.assertEqual(
            json.loads(self.path.read_text(encoding="utf-8")),
            {"repositories": {"owner/app": NOW.isoformat()}},
        )
        self.assertIn("  owner/app#7: 2 LGTM comments", printed)

    def test_a_clean_audit_sends_nothing(self):
        clean = audit.AuditResult(SINCE, (), (), ())
        with patch("prwarden.audit.run_audit", return_value=clean), patch(
            "prwarden.audit.send_slack_message"
        ) as send:
            audit.daily_audit(self.settings, {}, NOW, lambda _line: None)
        send.assert_not_called()

    def test_a_failure_is_said_and_never_fails_the_run(self):
        printed = []
        with patch("prwarden.audit.run_audit", side_effect=KeyError("number")), patch(
            "prwarden.audit.send_slack_message"
        ) as send:
            audit.daily_audit(self.settings, {}, NOW, printed.append)

        send.assert_not_called()
        self.assertIn("Audit of the reviewer's posts did not run", printed[0])
        # Not recorded as done, so the next run tries again.
        self.assertFalse(self.path.exists())


class GitHubReadTests(unittest.TestCase):
    repository = Repository("app", "owner/app")

    def test_only_the_accounts_posts_since_then_are_read(self):
        def respond(_repository, args, **_options):
            endpoint = args[-1] if args[-1].startswith("repos/") else args[2]
            if "issues/comments" in endpoint:
                self.assertIn("since=2026-12-03T08:00:00Z", endpoint)
                self.assertTrue(endpoint.endswith("&per_page=100&page=1"))
                return json.dumps(
                    (
                        [
                            {
                                "id": 1,
                                "user": {"login": "Reviewer"},
                                "issue_url": "https://api.example/issues/7",
                                "body": "x",
                                "created_at": RECENT,
                                "html_url": "u1",
                            },
                            {
                                "id": 2,
                                "user": {"login": "someone"},
                                "issue_url": ".../issues/7",
                                "created_at": RECENT,
                            },
                            {
                                "id": 3,
                                "user": {"login": "reviewer"},
                                "issue_url": ".../issues/7",
                                "created_at": OLD,
                            },
                        ]
                    )
                )
            if "pulls/comments" in endpoint:
                return json.dumps(
                    (
                        [
                            {
                                "user": {"login": "reviewer"},
                                "body": "finding\n" + github.REVIEW_COMMENT_MARKER,
                                "pull_request_review_id": 50,
                            }
                        ]
                    )
                )
            if endpoint.startswith("repos/owner/app/pulls?"):
                return json.dumps(
                    [
                        {"number": 7, "updated_at": RECENT},
                        {"number": 6, "updated_at": OLD},
                    ]
                )
            # GitHub filters the reviews by author, so others' are never read.
            self.assertEqual(args[2], "graphql")
            self.assertIn("author=reviewer", args)
            self.assertIn("number=7", args)
            return json.dumps(
                {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviews": {
                                    "totalCount": 2,
                                    "nodes": [
                                        {
                                            "databaseId": 51,
                                            "state": "APPROVED",
                                            "submittedAt": OLD,
                                        },
                                        {
                                            "databaseId": 50,
                                            "state": "COMMENTED",
                                            "commit": {"oid": HEAD},
                                            "submittedAt": RECENT,
                                        },
                                    ],
                                }
                            }
                        }
                    }
                }
            )

        with patch("prwarden.github._run_for", side_effect=respond):
            posts = github.list_account_posts(self.repository, "reviewer", SINCE)

        self.assertEqual([comment["id"] for comment in posts["comments"]], ["1"])
        self.assertEqual(posts["comments"][0]["number"], 7)
        self.assertEqual(
            [
                (review["id"], review["marked"], review["commit"])
                for review in posts["reviews"]
            ],
            [("50", True, HEAD)],
        )
        self.assertFalse(posts["truncated"])

    def test_a_flood_of_comments_is_read_only_so_far(self):
        """Anybody can comment on a public repository; an audit reads ten pages."""

        full = json.dumps([{"id": index} for index in range(100)])
        pages = []

        def respond(_repository, args, **_options):
            endpoint = args[2]
            if "comments?" in endpoint:
                pages.append(endpoint)
                return full
            return "[]"

        with patch("prwarden.github._run_for", side_effect=respond):
            posts = github.list_account_posts(self.repository, "reviewer", SINCE)

        self.assertEqual(len(pages), 2 * github.MAX_AUDITED_COMMENT_PAGES)
        self.assertTrue(posts["truncated"])

    def test_more_of_the_accounts_reviews_than_one_read_holds_is_said(self):
        nodes = [
            {"databaseId": index, "state": "COMMENTED", "submittedAt": RECENT}
            for index in range(100)
        ]
        payload = {
            "data": {
                "repository": {
                    "pullRequest": {"reviews": {"totalCount": 150, "nodes": nodes}}
                }
            }
        }
        with patch("prwarden.github._run_for", return_value=json.dumps(payload)):
            found, more = github._account_reviews(self.repository, 7, "reviewer", SINCE)
        self.assertEqual((len(found), more), (100, True))

        # The earliest read is already before the window: nothing in it was missed.
        nodes[0]["submittedAt"] = OLD
        with patch("prwarden.github._run_for", return_value=json.dumps(payload)):
            found, more = github._account_reviews(self.repository, 7, "reviewer", SINCE)
        self.assertEqual((len(found), more), (99, False))

    def test_only_not_found_says_a_post_is_gone(self):
        missing = CommandError(
            "gh exited with 1", error_output="gh: Not Found (HTTP 404)"
        )
        with patch("prwarden.github._run_for", side_effect=[missing, missing]) as run:
            self.assertFalse(github.post_exists(self.repository, 7, "9", None))
        self.assertEqual(
            [call.args[1][2] for call in run.call_args_list],
            [
                "repos/owner/app/pulls/7/reviews/9",
                "repos/owner/app/issues/comments/9",
            ],
        )
        with patch("prwarden.github._run_for", side_effect=[missing, "9"]):
            self.assertTrue(github.post_exists(self.repository, 7, "9", None))
        with patch(
            "prwarden.github._run_for", side_effect=CommandError("HTTP 502")
        ):
            with self.assertRaises(CommandError):
                github.post_exists(self.repository, 7, "9", False)


if __name__ == "__main__":
    unittest.main()
