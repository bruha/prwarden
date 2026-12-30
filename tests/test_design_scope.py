"""The design level's scope check, held to the issue when the pull request links one."""

import unittest
from dataclasses import replace

from prwarden.engine import (
    DESIGN_LEVEL,
    build_design_prompt,
    build_design_verification_prompt,
)
from prwarden.models import (
    DesignFinding,
    FindingEvidence,
    LinkedIssue,
    PullRequest,
    Repository,
    ReviewMaterial,
)


REPOSITORY = Repository("app", "owner/app")
ASKED = PullRequest(
    1, "Add CSV export", "Adds the CSV export the report page asks for.", "a", "h", "u"
)
ISSUE = LinkedIssue(source="jira", reference="APP-12", title="Export reports")
SCOPE = "change_outside_stated_intent"


def material(**changes) -> ReviewMaterial:
    base = ReviewMaterial(
        diff="diff --git a/api.py b/api.py\n+++ b/api.py\n@@ -0,0 +1 @@\n+route = 1",
        added_lines={"api.py": frozenset({1})},
        level=DESIGN_LEVEL,
    )
    return replace(base, **changes)


def candidate(category: str = SCOPE) -> DesignFinding:
    return DesignFinding(
        severity="MEDIUM",
        title="t",
        category=category,
        problem="p",
        consequence="c",
        why_not_preference="w",
        alternative="a",
        citations=(FindingEvidence("api.py", 1, "route", "r"),),
    )


class ReviewerTests(unittest.TestCase):
    def test_with_an_issue_a_description_explains_a_file_only_by_a_reason(
        self,
    ) -> None:
        """A description written from the diff says what every file does."""

        prompt = build_design_prompt(
            REPOSITORY, ASKED, material(linked_issues=(ISSUE,))
        )

        self.assertIn("whose change no linked issue asks", prompt)
        self.assertIn(
            "A description that only says what the file's change does gives no",
            prompt,
        )
        self.assertNotIn("whose change neither the", prompt)

    def test_without_an_issue_the_description_explains_as_before(self) -> None:
        prompt = build_design_prompt(REPOSITORY, ASKED, material())

        self.assertIn("whose change neither the", prompt)
        self.assertNotIn("only says what the file's change does", prompt)

    def test_an_issue_left_unread_lets_the_description_explain_again(self) -> None:
        """A file built for the unread issue would read as nobody's request."""

        prompt = build_design_prompt(
            REPOSITORY,
            ASKED,
            material(linked_issues=(ISSUE,), unread_issues=("APP-13",)),
        )

        self.assertIn("whose change neither the", prompt)
        self.assertNotIn("only says what the file's change does", prompt)


    def test_an_issue_cut_to_fit_lets_the_description_explain_again(self) -> None:
        """A requirement past the cut would read as nobody's request."""

        prompt = build_design_prompt(
            REPOSITORY,
            ASKED,
            material(linked_issues=(replace(ISSUE, truncated=True),)),
        )

        self.assertIn("whose change neither the", prompt)
        self.assertNotIn("only says what the file's change does", prompt)


class VerifierTests(unittest.TestCase):
    def verify(self, category: str = SCOPE, **changes) -> str:
        return build_design_verification_prompt(
            REPOSITORY,
            ASKED,
            material(design_candidates=(candidate(category),), **changes),
        )

    def test_the_verifier_holds_scope_to_the_rule_the_reviewer_read(self) -> None:
        with_issue = self.verify(linked_issues=(ISSUE,))
        without = self.verify()

        self.assertIn(
            "description that only says what the change does gives no reason",
            with_issue,
        )
        self.assertNotIn("does explain the change", with_issue)
        self.assertIn("does explain the change", without)
        self.assertNotIn("only says what the change does", without)

    def test_an_issue_left_unread_lets_the_verifier_read_as_before(self) -> None:
        prompt = self.verify(linked_issues=(ISSUE,), unread_issues=("APP-13",))

        self.assertIn("does explain the change", prompt)
        self.assertNotIn("only says what the change does", prompt)

    def test_an_issue_cut_to_fit_lets_the_verifier_read_as_before(self) -> None:
        prompt = self.verify(linked_issues=(replace(ISSUE, truncated=True),))

        self.assertIn("does explain the change", prompt)
        self.assertNotIn("only says what the change does", prompt)

    def test_another_category_reads_no_scope_test(self) -> None:
        prompt = self.verify("contract_mismatch", linked_issues=(ISSUE,))

        self.assertNotIn(f"it is a `{SCOPE}` candidate", prompt)


if __name__ == "__main__":
    unittest.main()
