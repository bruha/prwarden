"""Text a description strikes through is withdrawn, so no review reads it.

GitHub decides what is struck: the fixtures below are what its Markdown endpoint
returned, `gh api markdown`, for the Markdown beside each.
"""

import json
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from prwarden import cli, github
from prwarden.commands import CommandError
from prwarden.models import PullRequest, Repository
from prwarden.strikethrough import may_strike, unstruck_text

REPOSITORY = Repository("app", "acme/app", Path("."))

# "## Acceptance criteria\n\n- Invoices export as CSV.\n- Totals match the screen.\n"
# "- ~~Each export is emailed to finance.~~\n"
STRUCK_ITEM = (
    "<h2>Acceptance criteria</h2>\n<ul>\n<li>Invoices export as CSV.</li>\n"
    "<li>Totals match the screen.</li>\n"
    "<li><del>Each export is emailed to finance.</del></li>\n</ul>"
)
STRUCK_ITEM_TEXT = (
    "## Acceptance criteria\n\n- Invoices export as CSV.\n- Totals match the screen."
)
# A description using most of what GitHub's Markdown offers, struck in each part.
EVERYTHING = """\
<p>Adds the export <del>and the PDF</del> for <a class="user-mention notranslate" \
data-hovercard-type="user" href="https://github.com/octocat">@octocat</a>, see \
<a href="https://example.org/spec" rel="nofollow">the spec</a> and #12.</p>
<ul class="contains-task-list">
<li class="task-list-item"><input type="checkbox" id="" disabled="" \
class="task-list-item-checkbox" aria-label="Incomplete task"> <del>Email it</del></li>
<li class="task-list-item"><input type="checkbox" id="" disabled="" \
class="task-list-item-checkbox" aria-label="Completed task" checked=""> Write \
<code class="notranslate">~~code~~</code> tests
<ol>
<li>nested <del>gone</del> kept</li>
</ol>
</li>
</ul>
<blockquote>
<p><del>Withdrawn quote.</del></p>
<p>Kept quote.</p>
</blockquote>
<div class="highlight highlight-source-python"><pre class="notranslate">\
<span class="pl-s1">total</span> <span class="pl-c1">=</span> \
<span class="pl-s1">a</span> <span class="pl-c1">~</span><span class="pl-c1">~</span> \
<span class="pl-s1">b</span>  <span class="pl-c"># ~~kept~~</span></pre></div>
<markdown-accessiblity-table><table role="table">
<thead>
<tr>
<th>Field</th>
<th align="center">Kept</th>
</tr>
</thead>
<tbody>
<tr>
<td><del>VAT</del></td>
<td align="center">net | gross</td>
</tr>
<tr>
<td><del>Old</del></td>
<td align="center"><del>row</del></td>
</tr>
</tbody>
</table></markdown-accessiblity-table>
<s>
<p>Withdrawn paragraph.</p>
</s>
<p><a target="_blank" rel="noopener noreferrer nofollow" \
href="https://camo.githubusercontent.com/94217102/6874"><img \
src="https://camo.githubusercontent.com/94217102/6874" alt="chart" \
data-canonical-src="https://example.org/c.png" style="max-width: 100%;"></a> and \
Takes ~5 minutes.</p>
<details><summary>Notes</summary>
<p>Line one<br>
line two &amp; &lt;three&gt;</p>
</details>"""
EVERYTHING_TEXT = """\
Adds the export for @octocat, see [the spec](https://example.org/spec) and #12.

- [x] Write `~~code~~` tests
  1. nested kept

> Kept quote.

```python
total = a ~~ b  # ~~kept~~
```

| Field | Kept |
| --- | --- |
|  | net \\| gross |

![chart](https://example.org/c.png) and Takes ~5 minutes.

Notes

Line one
line two & <three>"""


class MayStrikeTests(unittest.TestCase):
    def test_a_tilde_or_a_strike_tag_may_strike(self) -> None:
        for text in ("~~a~~", "~5 min", "<del>a</del>", "<S>a", "<strike >a", "<s/>"):
            with self.subTest(text=text):
                self.assertTrue(may_strike(text))

    def test_text_without_either_cannot(self) -> None:
        for text in ("", "Plain text", "<span>a</span> <small>b</small>", "a < b"):
            with self.subTest(text=text):
                self.assertFalse(may_strike(text))


class UnstruckTextTests(unittest.TestCase):
    def test_a_struck_list_item_leaves_nothing_behind(self) -> None:
        self.assertEqual(unstruck_text(STRUCK_ITEM), STRUCK_ITEM_TEXT)

    def test_every_struck_part_goes_and_the_rest_reads_as_markdown(self) -> None:
        self.assertEqual(unstruck_text(EVERYTHING), EVERYTHING_TEXT)

    def test_a_rendering_that_strikes_nothing_says_so(self) -> None:
        # "Takes ~5 minutes, see ~/src and ~~~e~~~ and `~~code~~`." and "<s></s>".
        for html in (
            "<p>Takes ~5 minutes, see ~/src and ~~~e~~~ and "
            '<code class="notranslate">~~code~~</code>.</p>',
            "<p>Plain <s></s> empty.</p>",
        ):
            with self.subTest(html=html):
                self.assertIsNone(unstruck_text(html))

    def test_a_strike_tag_reaches_across_paragraphs(self) -> None:
        # "text\n<s>\n\nafter\n\n</s>\n\nlast"
        html = "<p>text<br>\n<s></s></p><s>\n<p>after</p>\n</s>\n<p>last</p>"

        self.assertEqual(unstruck_text(html), "text\n\nlast")

    def test_a_struck_image_counts_and_footnotes_read_as_markdown(self) -> None:
        # "Footnote[^1] and <del>![old](old.png)</del> kept.\n\n[^1]: The ~~old~~ note."
        html = (
            '<p>Footnote<sup><a href="#user-content-fn-1" id="user-content-fnref-1" '
            'data-footnote-ref="" aria-describedby="footnote-label">1</a></sup> and '
            '<del><a target="_blank" rel="noopener noreferrer" href="old.png">'
            '<img src="old.png" alt="old" style="max-width: 100%;"></a></del> '
            "kept.</p>\n"
            '<section data-footnotes="" class="footnotes"><h2 id="footnote-label" '
            'class="sr-only">Footnotes</h2>\n<ol>\n<li id="user-content-fn-1">\n'
            '<p>The <del>old</del> note. <a href="#user-content-fnref-1" '
            'data-footnote-backref="" aria-label="Back to reference 1" '
            'class="data-footnote-backref">↩</a></p>\n</li>\n</ol>\n</section>'
        )

        self.assertEqual(
            unstruck_text(html),
            "Footnote[^1] and kept.\n\n## Footnotes\n\n1. The note.",
        )

    def test_a_description_struck_whole_says_nothing(self) -> None:
        self.assertEqual(unstruck_text("<p><del>Adds the export.</del></p>"), "")

    def test_a_code_span_keeps_every_space_github_kept(self) -> None:
        # "~~Old~~ Require the exact token `a  b` and ` lead` and `` `x` ``."
        html = (
            '<p><del>Old</del> Require the exact token <code class="notranslate">'
            'a  b</code> and <code class="notranslate"> lead</code> and '
            '<code class="notranslate">`x`</code>.</p>'
        )

        self.assertEqual(
            unstruck_text(html),
            "Require the exact token `a  b` and ` lead` and `` `x` ``.",
        )

    def test_tags_without_a_markdown_marker_are_kept_as_written(self) -> None:
        """`10<sup>6</sup>` read as `106` is a different requirement."""

        # "~~Old limit.~~ Require 10<sup>6</sup> bytes, x<sub>1</sub> != x<sup>1</sup>,
        # <kbd>Ctrl</kbd>+<kbd>C</kbd>, and <ins>new</ins> text."
        html = (
            "<p><del>Old limit.</del> Require 10<sup>6</sup> bytes, x<sub>1</sub> != "
            "x<sup>1</sup>, <kbd>Ctrl</kbd>+<kbd>C</kbd>, and <ins>new</ins> text.</p>"
        )

        self.assertEqual(
            unstruck_text(html),
            "Require 10<sup>6</sup> bytes, x<sub>1</sub> != x<sup>1</sup>, "
            "<kbd>Ctrl</kbd>+<kbd>C</kbd>, and <ins>new</ins> text.",
        )

    def test_an_image_keeps_a_link_that_goes_somewhere_else(self) -> None:
        # "~~Old~~ Implement [![the spec](thumb.png)](spec.pdf) and
        # ![self](https://example.org/s.png)": GitHub links the second to itself.
        html = (
            '<p><del>Old</del> Implement <a href="spec.pdf"><img src="thumb.png" '
            'alt="the spec" style="max-width: 100%;"></a> and <a target="_blank" '
            'rel="noopener noreferrer nofollow" href="https://camo.githubusercontent'
            '.com/d63f/6874"><img src="https://camo.githubusercontent.com/d63f/6874" '
            'alt="self" data-canonical-src="https://example.org/s.png" '
            'style="max-width: 100%;"></a></p>'
        )

        self.assertEqual(
            unstruck_text(html),
            "Implement [![the spec](thumb.png)](spec.pdf) and "
            "![self](https://example.org/s.png)",
        )

    def test_deep_nesting_cannot_exhaust_the_stack(self) -> None:
        html = (
            "<blockquote>" * 20000
            + "<p><del>gone</del> kept</p>"
            + "</blockquote>" * 20000
        )

        text = unstruck_text(html)

        self.assertIn("kept", text)
        self.assertNotIn("gone", text)


class RenderTests(unittest.TestCase):
    def test_github_renders_it_as_the_repositorys_account_and_as_a_read(self) -> None:
        with patch("prwarden.github._run_for", return_value="<p>x</p>") as run:
            html = github.render_markdown(REPOSITORY, "a ~~b~~ `</pr-body>`")

        self.assertEqual(html, "<p>x</p>")
        repository, args = run.call_args.args
        self.assertIs(repository, REPOSITORY)
        self.assertEqual(
            args, ["gh", "api", "markdown", "--method", "POST", "--input", "-"]
        )
        options = run.call_args.kwargs
        self.assertTrue(options["retry_transient"])
        self.assertEqual(
            json.loads(options["input_text"]),
            {"text": "a ~~b~~ `</pr-body>`", "mode": "gfm"},
        )


class ControllerTests(unittest.TestCase):
    """The controller asks GitHub only when something may be struck."""

    def read(self, text: str, **render) -> "tuple[str, str]":
        with patch("prwarden.cli.render_markdown", **render) as call, patch(
            "sys.stdout", new_callable=StringIO
        ) as output:
            result = cli._without_struck_text(REPOSITORY, text, "the description")
        self.render = call
        return result, output.getvalue()

    def test_text_that_cannot_strike_is_never_sent(self) -> None:
        text = "Adds the export."

        result, printed = self.read(text, side_effect=AssertionError("sent"))

        self.assertIs(result, text)
        self.assertEqual(printed, "")

    def test_a_rendering_that_strikes_something_replaces_the_text(self) -> None:
        result, printed = self.read("- ~~a~~", return_value=STRUCK_ITEM)

        self.assertEqual(result, STRUCK_ITEM_TEXT)
        self.render.assert_called_once_with(REPOSITORY, "- ~~a~~")
        self.assertIn("Leaving out what the description strikes through", printed)

    def test_text_github_strikes_nothing_in_is_read_as_written(self) -> None:
        text = "Takes ~5 minutes."

        result, printed = self.read(text, return_value="<p>Takes ~5 minutes.</p>")

        self.assertIs(result, text)
        self.assertEqual(printed, "")

    def test_text_github_cannot_render_is_read_whole_and_reported(self) -> None:
        text = "~~Withdrawn~~ kept"

        result, printed = self.read(
            text, side_effect=CommandError("gh exited with 1: HTTP 502")
        )

        self.assertIs(result, text)
        self.assertIn("Could not ask GitHub what the description strikes", printed)
        self.assertIn("HTTP 502", printed)

    def test_a_pull_request_is_read_without_its_struck_text(self) -> None:
        pull_request = PullRequest(7, "Title", "- ~~a~~", "author", "a" * 40, "url")
        plain = PullRequest(7, "Title", "Adds it.", "author", "a" * 40, "url")
        with patch(
            "prwarden.cli.render_markdown", return_value=STRUCK_ITEM
        ), patch("sys.stdout"):
            readable = cli._readable_pull_request(REPOSITORY, pull_request)
            unchanged = cli._readable_pull_request(REPOSITORY, plain)

        self.assertEqual(readable.body, STRUCK_ITEM_TEXT)
        self.assertEqual(
            (readable.number, readable.head_sha), (7, pull_request.head_sha)
        )
        self.assertIs(unchanged, plain)


if __name__ == "__main__":
    unittest.main()
