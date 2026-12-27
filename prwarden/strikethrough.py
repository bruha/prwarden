"""Text a description strikes through, which it no longer says.

Striking a line through is how a pull request's description, or an issue's, withdraws
something without deleting it: a requirement dropped, a plan replaced. Whoever reads
the rendered description skips it, so a review must too, or it holds the change to
what nobody asks for any more and reports it missing.

GitHub's Markdown strikes through text between one or two tildes, `~~like this~~`,
and inside the `<del>`, `<s>`, and `<strike>` tags. This removes that text by the
rules GitHub renders it with, and leaves code, URLs, HTML comments, and escaped
tildes as they were written. Markdown's blocks are read only as far as a strike
needs them: a pair of tildes must share a paragraph, a list item, a heading, or a
table cell, and nothing inside fenced code is struck. Indented code and raw HTML
blocks are read as text, so a pair of tildes there, which GitHub shows as written,
is removed as well. Jira marks struck text in its own document format, which
`linked_issues` reads.
"""

import bisect
import re
import string
import unicodedata
from typing import Optional

# The block quote and list item markers before a line's own content.
_CONTAINERS = r"[ \t]*(?:(?:>|[-+*][ \t]|[0-9]{1,9}[.)][ \t])[ \t]*)*"
_FENCE = re.compile(_CONTAINERS + r"(?P<fence>`{3,}|~{3,})(?P<info>.*)")
_QUOTE = re.compile(r"(?:[ \t]*>)*")
# A list item's marker and the spaces after it, which its content is indented past.
_LIST_ITEM = re.compile(r"[ \t]*(?:[-+*]|[0-9]{1,9}[.)])[ \t]+")
# A line that starts a block of its own, ending the paragraph above it.
_BLOCK_START = re.compile(
    r"[ \t]*(?:[-+*](?:[ \t]|$)|[0-9]{1,9}[.)](?:[ \t]|$)|#{1,6}(?:[ \t]|$))"
)
# A heading, a thematic break, or a setext underline: blocks one line long.
_ONE_LINE_BLOCK = re.compile(r"[ \t]*(?:#{1,6}(?:[ \t]|$)|(?:[-*_=][ \t]*)+$)")
_TABLE_DELIMITER = re.compile(
    r"[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*"
)
# One HTML attribute, whose quoted value may hold angle brackets, `alt="<s>"`.
_ATTRIBUTE = (
    r"\s+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"""(?:\s*=\s*(?:[^\s"'=<>`]+|'[^']*'|"[^"]*"))?"""
)
_STRIKE_TAG = re.compile(
    r"<(?:(?P<open>del|s|strike)(?:" + _ATTRIBUTE + r")*\s*"
    r"|/(?P<close>del|s|strike)\s*)>",
    re.IGNORECASE,
)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Text whose tildes and tags GitHub never reads as a strike: an HTML tag of any
# other kind, an autolink, a link's destination, and a bare URL.
_HTML_TAG = re.compile(
    r"<[A-Za-z][A-Za-z0-9-]*(?:" + _ATTRIBUTE + r")*\s*/?>|</[A-Za-z][A-Za-z0-9-]*\s*>"
)
_AUTOLINK = re.compile(
    r"<(?:[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*"
    r"|[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)>"
)
_LINK_DESTINATION = re.compile(
    r"\]\([ \t]*(?:<[^<>\r\n]*>|[^\s()<]*(?:\([^\s()]*\)[^\s()<]*)*)"
)
_BARE_URL = re.compile(r"(?:https?://|www\.)[^\s<]*")
# GitHub leaves these off the end of a bare URL, so a strike may close after one.
_URL_TRAILING = "?!.,:*_~"
# What a list item, a quote, or a heading is left holding once its text is struck.
_ONLY_MARKERS = re.compile(
    r"\s*(?:>\s*)*(?:(?:[-+*]|[0-9]{1,9}[.)]|#{1,6})\s*)?(?:\[[ xX]\]\s*)?"
)
_ASCII_PUNCTUATION = frozenset(string.punctuation)
_LINE_END = re.compile(r"\r|\n")


def without_strikethrough(markdown: str) -> str:
    """Return GitHub Markdown without the text it renders struck through.

    A line the strike leaves holding only a list, quote, or heading marker goes with
    it, so a struck list item leaves no empty item behind.
    """

    if "~" not in markdown and "<" not in markdown:
        return markdown
    literal = bytearray(len(markdown))
    for comment in _HTML_COMMENT.finditer(markdown):
        literal[comment.start() : comment.end()] = b"\x01" * len(comment.group())
    spans = _inline_spans(markdown, literal)
    for start, end in spans:
        _mark_literal(markdown, start, end, literal)
    struck = _struck_tags(markdown, spans, literal)
    for start, end in spans:
        struck.extend(_struck_tildes(markdown, start, end, literal))
    return _without(markdown, struck)


def _lines(text: str) -> "list[tuple[int, int, int]]":
    """Return each line's start, the end of its content, and where the next begins."""

    lines = []
    start = 0
    for ending in re.finditer(r"\r\n|\r|\n", text):
        lines.append((start, ending.start(), ending.end()))
        start = ending.end()
    if start < len(text):
        lines.append((start, len(text), len(text)))
    return lines


def _inline_spans(text: str, literal: bytearray) -> "list[list[int]]":
    """Return the spans a strike may cross, in order, marking fenced code literal.

    Each span is one paragraph, list item, quote paragraph, heading, or table cell.
    """

    lines = _lines(text)
    spans: "list[list[int]]" = []
    open_span = False
    previous_one_line = False
    depth = 0
    in_table = False
    # Where the content of the list item still open starts, after its quote markers.
    item_indent = 0
    index = 0
    while index < len(lines):
        start, content_end, end = lines[index]
        content = text[start:content_end]
        fence = _FENCE.fullmatch(content)
        if fence and not (fence["fence"][0] == "`" and "`" in fence["info"]):
            index, item_indent = _skip_code_block(
                text, lines, index, fence, item_indent, literal
            )
            open_span = in_table = False
            continue
        index += 1
        if not content.strip():
            open_span = in_table = False
            continue
        quote = _QUOTE.match(content)
        inner = content[quote.end() :]
        if not inner.strip():
            # A line of nothing but quote markers ends a quoted paragraph, as a
            # blank line ends any other.
            open_span = in_table = False
            continue
        item = _LIST_ITEM.match(inner)
        if item:
            item_indent = item.end()
        elif _indent(inner) < item_indent and not open_span:
            item_indent = 0
        if in_table and not _BLOCK_START.match(inner):
            spans.extend(_cells(text, start, content_end))
            continue
        in_table = False
        if (
            open_span
            and "|" in content
            and _TABLE_DELIMITER.fullmatch(content)
            and "|" in text[spans[-1][0] : spans[-1][1]].splitlines()[-1]
        ):
            # The line above was the table's header row, not paragraph text.
            header_start = lines[index - 2][0]
            header_end = lines[index - 2][1]
            if spans[-1][0] >= header_start:
                spans.pop()
            else:
                spans[-1][1] = header_start
            spans.extend(_cells(text, header_start, header_end))
            open_span = False
            in_table = True
            continue
        one_line = bool(_ONE_LINE_BLOCK.match(inner))
        starts_block = one_line or bool(_BLOCK_START.match(inner))
        line_depth = quote.group().count(">")
        # A line quoted less deeply than the paragraph above continues it lazily.
        if (
            open_span
            and not starts_block
            and not previous_one_line
            and line_depth <= depth
        ):
            spans[-1][1] = end
        else:
            spans.append([start, end])
            depth = line_depth
        open_span = True
        previous_one_line = one_line
    return spans


def _skip_code_block(
    text: str,
    lines: "list[tuple[int, int, int]]",
    index: int,
    fence: "re.Match[str]",
    item_indent: int,
    literal: bytearray,
) -> "tuple[int, int]":
    """Mark the fenced code block opening at line ``index`` literal.

    The block ends at its closing fence. Inside a quote or a list item it also ends
    at the first line that container does not hold, as GitHub ends it; at the top
    level it runs to the end of the text. Return the index of the line after it and
    the indent of the list item still open there.
    """

    prefix = fence.string[: fence.start("fence")]
    depth = prefix.count(">")
    own = prefix[prefix.rfind(">") + 1 :]
    if _LIST_ITEM.match(own):
        item_indent = len(own)
    elif _indent(own) < item_indent:
        item_indent = 0
    marker = fence["fence"]
    close = re.compile(
        r"(?:[ \t]*>)*[ \t]*"
        + re.escape(marker[0])
        + "{"
        + str(len(marker))
        + r",}[ \t]*"
    )
    start = lines[index][0]
    last = index + 1
    while last < len(lines):
        line_start, content_end, _ = lines[last]
        quote = _QUOTE.match(text, line_start, content_end)
        inner = text[quote.end() : content_end]
        if depth and quote.group().count(">") < depth:
            break
        if item_indent and inner.strip() and _indent(inner) < item_indent:
            item_indent = 0
            break
        last += 1
        if close.fullmatch(text, line_start, content_end):
            break
    code_end = lines[last - 1][2]
    literal[start:code_end] = b"\x01" * (code_end - start)
    return last, item_indent


def _indent(text: str) -> int:
    return len(text) - len(text.lstrip(" \t"))


def _cells(text: str, start: int, end: int) -> "list[list[int]]":
    """Return the cells of one table row, split at each pipe not escaped."""

    cells = []
    cell_start = start
    position = start
    while position < end:
        if text[position] == "\\":
            position += 2
            continue
        if text[position] == "|":
            if position > cell_start:
                cells.append([cell_start, position])
            cell_start = position + 1
        position += 1
    if cell_start < end:
        cells.append([cell_start, end])
    return cells


def _mark_literal(text: str, start: int, end: int, literal: bytearray) -> None:
    """Mark what in one span is never a strike: escapes, code, tags, and URLs."""

    position = start
    while position < end:
        if literal[position]:
            position += 1
            continue
        character = text[position]
        stop = position
        if character == "\\" and position + 1 < end:
            if text[position + 1] in _ASCII_PUNCTUATION:
                stop = position + 2
        elif character == "`":
            stop = position
            while stop < end and text[stop] == "`":
                stop += 1
            stop = _closing_backticks(text, stop, end, stop - position) or stop
        elif character == "<":
            match = _AUTOLINK.match(text, position, end) or _HTML_TAG.match(
                text, position, end
            )
            if match and not _STRIKE_TAG.fullmatch(match.group()):
                stop = match.end()
        elif character == "]":
            match = _LINK_DESTINATION.match(text, position, end)
            if match:
                stop = match.end()
        elif character in "hw":
            match = _BARE_URL.match(text, position, end)
            if match:
                stop = position + len(match.group().rstrip(_URL_TRAILING))
        if stop > position:
            literal[position:stop] = b"\x01" * (stop - position)
            position = stop
        else:
            position += 1


def _closing_backticks(text: str, position: int, end: int, length: int) -> int:
    """Return the end of the backtick run that closes a code span, or 0 for none."""

    while position < end:
        found = text.find("`", position, end)
        if found < 0:
            return 0
        stop = found
        while stop < end and text[stop] == "`":
            stop += 1
        if stop - found == length:
            return stop
        position = stop
    return 0


def _struck_tags(
    text: str, spans: "list[list[int]]", literal: bytearray
) -> "list[tuple[int, int]]":
    """Return what the `<del>`, `<s>`, and `<strike>` tags enclose, tags included.

    A closing tag closes the latest one still open. As GitHub renders them, `<del>`
    written inside a paragraph ends with that paragraph when nothing closes it
    sooner, while `<del>` on a line of its own, `<s>`, and `<strike>` reach across
    paragraphs, to the end of the description when nothing closes them.
    """

    tags = [
        (match, span)
        for span in spans
        for match in _STRIKE_TAG.finditer(text, span[0], span[1])
        if not literal[match.start()]
    ]
    struck: "list[tuple[int, int]]" = []
    # Each tag opened: the match, its span, whether that span's end closes it, and
    # whether it is closed. Closed entries leave the stack only on reaching its top.
    stack: "list[list]" = []
    span_openers: "list[list]" = []
    current_span: "Optional[list[int]]" = None
    first_line = ""
    for match, span in tags:
        if span is not current_span:
            for entry in span_openers:
                if not entry[3]:
                    entry[3] = True
                    struck.append((entry[0].start(), _content_end(text, entry[1])))
            span_openers = []
            current_span = span
            line_end = _LINE_END.search(text, span[0], span[1])
            first_line = text[span[0] : line_end.start() if line_end else span[1]]
            first_line = first_line.strip()
        if match["open"]:
            inline = match["open"].lower() == "del" and first_line != match.group()
            entry = [match, span, inline, False]
            stack.append(entry)
            if inline:
                span_openers.append(entry)
            continue
        while stack and stack[-1][3]:
            stack.pop()
        if stack:
            entry = stack.pop()
            entry[3] = True
            struck.append((entry[0].start(), match.end()))
    for match, span, inline, closed in stack:
        if not closed:
            end = _content_end(text, span) if inline else len(text)
            struck.append((match.start(), end))
    return struck


def _content_end(text: str, span: "list[int]") -> int:
    """Return where a span's text ends, before the line ending that closes it."""

    end = span[1]
    while end > span[0] and text[end - 1] in "\r\n":
        end -= 1
    return end


def _struck_tildes(
    text: str, start: int, end: int, literal: bytearray
) -> "list[tuple[int, int]]":
    """Return the text one span strikes between tildes, the tildes included.

    One or two tildes open a strike when they lean on the text after them and close
    one when they lean on the text before, as GitHub's emphasis rules say; a closer
    ends the latest opener, and only one of the same length strikes anything.
    """

    struck: "list[tuple[int, int]]" = []
    openers: "list[tuple[int, int]]" = []
    position = start
    while position < end:
        if text[position] != "~" or literal[position]:
            position += 1
            continue
        stop = position
        while stop < end and text[stop] == "~" and not literal[stop]:
            stop += 1
        length = stop - position
        if length <= 2:
            before = text[position - 1] if position > start else " "
            after = text[stop] if stop < end else " "
            if _leans_on(after, before) and openers:
                opener, opener_length = openers.pop()
                if opener_length == length:
                    struck.append((opener, stop))
            elif _leans_on(before, after):
                openers.append((position, length))
        position = stop
    return struck


def _leans_on(before: str, after: str) -> bool:
    """Return whether a delimiter between ``before`` and ``after`` is left-flanking.

    Swapping the two answers whether it is right-flanking.
    """

    if after.isspace():
        return False
    return not _punctuation(after) or before.isspace() or _punctuation(before)


def _punctuation(character: str) -> bool:
    return character in _ASCII_PUNCTUATION or unicodedata.category(
        character
    ).startswith("P")


def _with_emphasis(text: str, start: int, end: int) -> "tuple[int, int]":
    """Return a struck span with the emphasis around only it, `**~~so~~**`."""

    while 0 < start and end < len(text) and text[end] in "*_":
        if text[start - 1] != text[end]:
            break
        start -= 1
        end += 1
    return start, end


def _without(text: str, struck: "list[tuple[int, int]]") -> str:
    """Return ``text`` without the ``struck`` spans and the lines they emptied."""

    if not struck:
        return text
    merged: "list[list[int]]" = []
    for start, end in sorted(_with_emphasis(text, *span) for span in struck):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    kept = []
    cuts = []
    position = 0
    length = 0
    for start, end in merged:
        kept.append(text[position:start])
        length += start - position
        cuts.append(length)
        position = end
    kept.append(text[position:])
    remainder = "".join(kept)
    lines = []
    for start, content_end, end in _lines(remainder):
        cut = bisect.bisect_left(cuts, start)
        emptied = cut < len(cuts) and cuts[cut] <= content_end
        if emptied and _ONLY_MARKERS.fullmatch(remainder, start, content_end):
            continue
        lines.append(remainder[start:end])
    return "".join(lines)
