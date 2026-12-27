"""Text a description strikes through is withdrawn, so no review reads it.

Each expected result was checked against GitHub's own renderer, `gh api markdown`:
what GitHub shows struck is gone, and everything it shows as written is kept.
"""

import unittest
from dataclasses import replace
from pathlib import Path

from prwarden.engine import (
    DESIGN_LEVEL,
    DOCS_LEVEL,
    build_design_prompt,
    build_docs_prompt,
    build_prompt,
    has_stated_intent,
)
from prwarden.models import PullRequest, Repository, ReviewMaterial
from prwarden.strikethrough import without_strikethrough

REPOSITORY = Repository("app", "acme/app", Path("."))
DESCRIPTION = (
    "## Acceptance criteria\n"
    "\n"
    "- Invoices export as CSV.\n"
    "- Totals match the screen.\n"
    "- ~~Each export is emailed to finance.~~\n"
)
PULL_REQUEST = PullRequest(7, "Title", DESCRIPTION, "author", "a" * 40, "url")
MATERIAL = ReviewMaterial(
    diff="diff --git a/app.py b/app.py\n+++ b/app.py\n@@ -0,0 +1 @@\n+value = 1",
    added_lines={"app.py": frozenset({1})},
)


class TildeTests(unittest.TestCase):
    def test_a_struck_list_item_goes_with_its_marker(self) -> None:
        self.assertEqual(
            without_strikethrough(DESCRIPTION),
            "## Acceptance criteria\n\n- Invoices export as CSV.\n"
            "- Totals match the screen.\n",
        )

    def test_one_or_two_tildes_strike_and_three_do_not(self) -> None:
        self.assertEqual(
            without_strikethrough("a ~b~ c ~~d~~ e ~~~f~~~ g"), "a  c  e ~~~f~~~ g"
        )

    def test_a_tilde_that_leans_on_nothing_strikes_nothing(self) -> None:
        for text in (
            "Takes ~5 minutes, not ~10.",
            "Spaced ~~ out ~~ tildes",
            "Mismatched ~a~~ b~~ lengths",
            "~ ~~ ~~~ ~~~~",
        ):
            with self.subTest(text=text):
                self.assertEqual(without_strikethrough(text), text)

    def test_tildes_strike_inside_a_word_as_github_does(self) -> None:
        self.assertEqual(without_strikethrough("foo~~bar~~baz 1~2~3"), "foobaz 13")

    def test_a_strike_crosses_lines_within_one_paragraph_or_item(self) -> None:
        self.assertEqual(
            without_strikethrough(
                "after ~~para\none~~ two\n- ~~item\n  continued~~ kept\n"
                "> ~~quoted\n> more~~ after\n> quote ~~a\nlazy~~ b"
            ),
            "after  two\n-  kept\n>  after\n> quote  b",
        )

    def test_a_strike_never_crosses_into_another_block(self) -> None:
        for text in (
            "- ~~one\n- two~~",
            "para ~~a\n\nb~~ end",
            "> Export ~~CSV\n>\n> and PDF~~ files",
            "| a | b |\n|---|---|\n| ~~x | y~~ |",
            "# ~~heading\nbody~~ text",
        ):
            with self.subTest(text=text):
                self.assertEqual(without_strikethrough(text), text)

    def test_a_table_cell_is_struck_alone(self) -> None:
        self.assertEqual(
            without_strikethrough(
                "| col ~~a~~ | b |\n| --- | :---: |\n| ~~one~~ | two \\| ~~three~~ |"
            ),
            "| col  | b |\n| --- | :---: |\n|  | two \\|  |",
        )

    def test_a_fence_inside_a_quote_or_item_ends_with_it(self) -> None:
        self.assertEqual(
            without_strikethrough("> ```\n> example\n\n~~APP-12~~ kept"),
            "> ```\n> example\n\n kept",
        )
        self.assertEqual(
            without_strikethrough("> ```\n> example\nlazy ~~x~~"),
            "> ```\n> example\nlazy ",
        )
        self.assertEqual(
            without_strikethrough(
                "- ```\n  code ~~a~~\n\n  more ~~b~~\n  ```\n~~c~~ d\n"
                "1. ```\n   code ~~e~~\n  ~~f~~ g"
            ),
            "- ```\n  code ~~a~~\n\n  more ~~b~~\n  ```\n d\n"
            "1. ```\n   code ~~e~~\n   g",
        )
        self.assertEqual(
            without_strikethrough("- item\n\n  ```\n  code ~~a~~\n\n~~e~~ f"),
            "- item\n\n  ```\n  code ~~a~~\n\n f",
        )

    def test_code_urls_comments_and_escapes_are_left_as_written(self) -> None:
        text = (
            "```\n~~fenced~~\n```\n"
            "~~~\n~~tilde fence~~\n~~~\n"
            "Use `~~` and ``a ` ~~b~~ ` c`` here\n"
            "Escaped \\~~no~~ text\n"
            "[k](https://x.org/~u/~v) https://x.org/~a~ <https://x.org/~b~>\n"
            "Mail <billing~eu~@example.org> as written\n"
            "<!-- use <s> or ~~this~~ -->\n"
            '<span title="~a~">x</span>'
        )

        self.assertEqual(without_strikethrough(text), text)

    def test_a_strike_may_hold_code_links_and_emphasis(self) -> None:
        self.assertEqual(
            without_strikethrough(
                "a ~~b `c~~` d~~ e ~~https://x.org/b~~ f [~~text~~](https://x.org) "
                "**~~bold~~** g"
            ),
            "a  e  f [](https://x.org)  g",
        )

    def test_crlf_line_endings_are_kept(self) -> None:
        self.assertEqual(
            without_strikethrough("Line\r\n~~struck~~ kept\r\n- ~~item~~\r\n- other"),
            "Line\r\n kept\r\n- other",
        )

    def test_text_without_a_strike_is_returned_unchanged(self) -> None:
        for text in ("", "Plain text", "a < b and c > d", "x ~ y"):
            with self.subTest(text=text):
                self.assertIs(without_strikethrough(text), text)


class TagTests(unittest.TestCase):
    def test_del_s_and_strike_tags_strike_what_they_hold(self) -> None:
        self.assertEqual(
            without_strikethrough(
                'a <del>b</del> c <S>d</S> e <strike >f</strike> <del class="x">g</del>'
            ),
            "a  c  e  ",
        )

    def test_misnested_tags_strike_from_the_first_open_to_the_last_close(self) -> None:
        self.assertEqual(
            without_strikethrough("a <del>b\nc</del> d <del>e <s>f</del> g</s> h"),
            "a  d  h",
        )

    def test_a_strike_tag_inside_an_attribute_value_strikes_nothing(self) -> None:
        text = (
            '<img alt="<s> is the deprecated HTML tag" src="diagram.png">\n\n'
            "Require encryption for every export."
        )

        self.assertEqual(without_strikethrough(text), text)
        self.assertEqual(
            without_strikethrough(
                "Text <span title='a <del> b'>x</span> ~~y~~ "
                '<del title="a>b">z</del> w'
            ),
            "Text <span title='a <del> b'>x</span>   w",
        )

    def test_an_unclosed_del_in_a_paragraph_ends_with_it(self) -> None:
        self.assertEqual(
            without_strikethrough("Keep <del>open only\n\nnext para</del> end"),
            "Keep \n\nnext para</del> end",
        )
        self.assertEqual(
            without_strikethrough("> x <del>y\n>\n> z</del> w"), "> x \n>\n> z</del> w"
        )

    def test_a_del_on_its_own_line_reaches_across_paragraphs(self) -> None:
        self.assertEqual(
            without_strikethrough("before\n\n<del>\n\nstruck\n\n</del>\n\nafter"),
            "before\n\n\nafter",
        )
        self.assertEqual(
            without_strikethrough("before\n\n<del>\n\nstruck\n\n- item\n"),
            "before\n\n",
        )

    def test_an_s_tag_reaches_across_paragraphs(self) -> None:
        self.assertEqual(
            without_strikethrough("text\n<s>\n\nafter\n\n</s>\n\nlast"),
            "text\n\nlast",
        )


class DescriptionTests(unittest.TestCase):
    """What a description strikes through reaches no level's prompt."""

    def test_no_level_reads_the_struck_text(self) -> None:
        prompts = {
            "code": build_prompt(REPOSITORY, PULL_REQUEST, MATERIAL, 10),
            "design": build_design_prompt(
                REPOSITORY, PULL_REQUEST, replace(MATERIAL, level=DESIGN_LEVEL)
            ),
            "docs": build_docs_prompt(
                REPOSITORY, PULL_REQUEST, replace(MATERIAL, level=DOCS_LEVEL)
            ),
        }

        for name, prompt in prompts.items():
            with self.subTest(name):
                self.assertIn("Totals match the screen.", prompt)
                self.assertNotIn("emailed to finance", prompt)

    def test_a_description_struck_whole_states_no_intent(self) -> None:
        struck = replace(PULL_REQUEST, body="~~Adds the export.~~\n")

        self.assertTrue(has_stated_intent(PULL_REQUEST, MATERIAL))
        self.assertFalse(has_stated_intent(struck, MATERIAL))


if __name__ == "__main__":
    unittest.main()
