"""Text a description strikes through, which it no longer says.

Striking a line through is how a pull request's description, or an issue's, withdraws
something without deleting it: a requirement dropped, a plan replaced. Whoever reads
the rendered description skips it, so a review must too, or it holds the change to
what nobody asks for any more and reports it missing.

Which text is struck is GitHub's to say. Its Markdown strikes through text between
one or two tildes and inside the `<del>`, `<s>`, and `<strike>` tags, by rules that
depend on code spans, fences, links, quotes, lists, and raw HTML, so the controller
asks GitHub to render the text and reads the struck elements out of GitHub's own HTML
rather than guessing at them. Text that strikes nothing is read exactly as written;
text that strikes something is read as GitHub shows it, without the struck parts,
written out with Markdown's markers for headings, lists, quotes, code, links, and
tables. A tilde GitHub shows as written stays as written, unescaped. Jira marks
struck text in its own document format, which `linked_issues` reads.
"""

import re
from html.parser import HTMLParser
from typing import Optional, Union

# What could make GitHub strike any text: a tilde, or a strike tag.
_MAY_STRIKE = re.compile(r"~|<(?:del|s|strike)(?=[\s/>])", re.IGNORECASE)
_STRIKE_TAGS = frozenset({"del", "s", "strike"})
_VOID_TAGS = frozenset(
    {"area", "br", "col", "embed", "hr", "img", "input", "source", "track", "wbr"}
)
# Elements whose own content is a block of its own rather than running text.
_BLOCK_TAGS = frozenset(
    {
        "article",
        "aside",
        "blockquote",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "markdown-accessiblity-table",
        "ol",
        "p",
        "pre",
        "section",
        "summary",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }
)
_SKIPPED_TAGS = frozenset({"script", "style", "svg", "template"})
# Inline elements that change what their text says and have no Markdown marker, so
# they are written back as the tag the author wrote: `10<sup>6</sup>` is not `106`.
_KEPT_INLINE_TAGS = frozenset(
    {
        "abbr",
        "bdi",
        "bdo",
        "cite",
        "dfn",
        "ins",
        "kbd",
        "mark",
        "q",
        "rp",
        "rt",
        "ruby",
        "samp",
        "small",
        "sub",
        "sup",
        "tt",
        "u",
        "var",
    }
)
# Deep enough for any real description; nesting below it is read as running text,
# so a description of ten thousand nested quotes cannot exhaust the stack.
MAX_DEPTH = 48
_UNCHECKED_TASK = "[ ]"
_CHECKED_TASK = "[x]"


def may_strike(markdown: str) -> bool:
    """Return whether GitHub could render any of ``markdown`` struck through."""

    return bool(_MAY_STRIKE.search(markdown))


def unstruck_text(html: str) -> Optional[str]:
    """Return GitHub's rendering of a description as Markdown, without what it strikes.

    ``html`` is what GitHub's Markdown endpoint returned. None means GitHub struck
    nothing, so the description is best read as it was written. An element struck
    whole, such as a list item or a table row, leaves nothing behind.
    """

    parser = _TreeBuilder()
    parser.feed(html)
    parser.close()
    if not parser.struck:
        return None
    return "\n\n".join(_blocks(parser.root)).strip()


class _Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag: str, attrs: "dict[str, str]") -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: "list[Union[_Node, str]]" = []


class _TreeBuilder(HTMLParser):
    """Build the element tree of GitHub's HTML, leaving out every struck element."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {})
        # Each open element's tag and the node its content goes into. Below
        # MAX_DEPTH an element shares its parent's node, so the tree stops growing.
        self.stack: "list[tuple[str, _Node]]" = [("root", self.root)]
        # Open elements whose content is struck, and open ones that hide theirs.
        self.striking = 0
        self.hiding = 0
        self.struck = False

    def handle_starttag(
        self, tag: str, attrs: "list[tuple[str, Optional[str]]]"
    ) -> None:
        self._start(tag, attrs, closed=tag in _VOID_TAGS)

    def handle_startendtag(
        self, tag: str, attrs: "list[tuple[str, Optional[str]]]"
    ) -> None:
        self._start(tag, attrs, closed=True)

    def _start(
        self, tag: str, attrs: "list[tuple[str, Optional[str]]]", closed: bool
    ) -> None:
        parent = self.stack[-1][1]
        if self.striking or self.hiding or tag in _STRIKE_TAGS or tag in _SKIPPED_TAGS:
            if tag == "img" and self.striking and not self.hiding:
                self.struck = True
            if not closed:
                self.stack.append((tag, parent))
                self.striking += tag in _STRIKE_TAGS
                self.hiding += tag in _SKIPPED_TAGS
            return
        node = _Node(tag, {name: value or "" for name, value in attrs})
        if closed:
            parent.children.append(node)
        elif len(self.stack) > MAX_DEPTH:
            self.stack.append((tag, parent))
        else:
            parent.children.append(node)
            self.stack.append((tag, node))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index][0] == tag:
                for closing, _ in self.stack[index:]:
                    self.striking -= closing in _STRIKE_TAGS
                    self.hiding -= closing in _SKIPPED_TAGS
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if self.striking or self.hiding:
            if self.striking and not self.hiding and data.strip():
                self.struck = True
            return
        self.stack[-1][1].children.append(data)


def _blocks(node: _Node) -> "list[str]":
    """Return the blocks a container holds, its running text as paragraphs."""

    blocks: "list[str]" = []
    run: "list[Union[_Node, str]]" = []

    def flush() -> None:
        text = _paragraph(run)
        if text:
            blocks.append(text)
        run.clear()

    for child in node.children:
        if isinstance(child, _Node) and child.tag in _BLOCK_TAGS:
            flush()
            blocks.extend(_block(child))
        else:
            run.append(child)
    flush()
    return blocks


def _block(node: _Node) -> "list[str]":
    tag = node.tag
    if tag == "p" or tag == "summary" or tag in ("dt", "dd", "figcaption"):
        text = _paragraph(node.children)
        return [text] if text else []
    if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        text = _paragraph(node.children)
        return ["#" * int(tag[1]) + " " + text] if text else []
    if tag == "hr":
        return ["---"]
    if tag in ("ul", "ol"):
        text = _list(node)
        return [text] if text else []
    if tag == "blockquote":
        inner = "\n\n".join(_blocks(node))
        if not inner:
            return []
        return ["\n".join(f"> {line}" if line else ">" for line in inner.split("\n"))]
    if tag == "pre":
        return [_code_block(node)]
    if tag == "table":
        text = _table(node)
        return [text] if text else []
    if tag == "div" and "highlight" in node.attrs.get("class", "").split():
        language = _highlight_language(node.attrs.get("class", ""))
        pre = next(
            (c for c in node.children if isinstance(c, _Node) and c.tag == "pre"), None
        )
        if pre is not None:
            return [_code_block(pre, language)]
    return _blocks(node)


def _list(node: _Node) -> str:
    ordered = node.tag == "ol"
    try:
        number = int(node.attrs.get("start", "1"))
    except ValueError:
        number = 1
    items = []
    for child in node.children:
        if not isinstance(child, _Node) or child.tag != "li":
            continue
        marker = f"{number}. " if ordered else "- "
        number += 1
        content = "\n".join(_blocks(child))
        if content.strip() in ("", _UNCHECKED_TASK, _CHECKED_TASK):
            continue
        indent = " " * len(marker)
        lines = content.split("\n")
        items.append(
            marker
            + lines[0]
            + "".join(f"\n{indent}{line}" if line else "\n" for line in lines[1:])
        )
    return "\n".join(items)


def _table(node: _Node) -> str:
    rows: "list[tuple[bool, list[str]]]" = []

    def collect(parent: _Node) -> None:
        for child in parent.children:
            if not isinstance(child, _Node):
                continue
            if child.tag == "tr":
                cells = [
                    _paragraph(cell.children).replace("\n", " ").replace("|", "\\|")
                    for cell in child.children
                    if isinstance(cell, _Node) and cell.tag in ("td", "th")
                ]
                header = any(
                    isinstance(cell, _Node) and cell.tag == "th"
                    for cell in child.children
                )
                if any(cells):
                    rows.append((header, cells))
            else:
                collect(child)

    collect(node)
    if not rows:
        return ""
    lines = []
    for index, (header, cells) in enumerate(rows):
        lines.append("| " + " | ".join(cells) + " |")
        if index == 0:
            lines.append("|" + "|".join(" --- " for _ in cells) + "|")
    return "\n".join(lines)


def _code_block(node: _Node, language: str = "") -> str:
    code = _raw_text(node).rstrip("\n")
    language = language or node.attrs.get("lang", "")
    fence = "```"
    while fence in code:
        fence += "`"
    return f"{fence}{language}\n{code}\n{fence}"


def _highlight_language(classes: str) -> str:
    for name in classes.split():
        for prefix in ("highlight-source-", "highlight-text-"):
            if name.startswith(prefix):
                return name[len(prefix) :]
    return ""


def _raw_text(node: _Node) -> str:
    """Return every character of text under ``node``, whitespace as it stands."""

    parts = []
    for child in node.children:
        if isinstance(child, str):
            parts.append(child)
        elif child.tag == "br":
            parts.append("\n")
        else:
            parts.append(_raw_text(child))
    return "".join(parts)


def _paragraph(children: "list[Union[_Node, str]]") -> str:
    """Return running text as one paragraph, its hard line breaks kept."""

    return _joined([piece for child in children for piece in _inline(child)])


# Running text is built from pieces: prose, whose whitespace collapses as HTML's
# does, literal text such as a code span, which keeps every space it has, and line
# breaks.
_TEXT = "text"
_LITERAL = "literal"
_BREAK = "break"


def _joined(pieces: "list[tuple[str, str]]") -> str:
    """Return pieces of running text as lines, prose collapsed and literals kept."""

    lines: "list[list[str]]" = [[]]
    space = False
    for kind, text in pieces:
        line = lines[-1]
        if kind == _BREAK:
            lines.append([])
            space = False
        elif kind == _LITERAL:
            if space and line:
                line.append(" ")
            line.append(text)
            space = False
        else:
            words = text.split()
            if words:
                if line and (space or text[0].isspace()):
                    line.append(" ")
                line.append(" ".join(words))
            space = (space and not words) or text[-1:].isspace()
    return "\n".join("".join(line) for line in lines).strip()


def _inline(child: "Union[_Node, str]") -> "list[tuple[str, str]]":
    if isinstance(child, str):
        return [(_TEXT, child)]
    tag = child.tag
    if tag == "br":
        return [(_BREAK, "")]
    if tag in _BLOCK_TAGS:
        # A block inside running text, as in a table cell, reads as its text.
        text = " ".join(_blocks(child)).replace("\n", " ")
        return [(_TEXT, " "), (_LITERAL, text), (_TEXT, " ")] if text else []
    if tag == "img":
        return [(_LITERAL, f"![{child.attrs.get('alt', '')}]({_image_source(child)})")]
    if tag == "input":
        if child.attrs.get("type") != "checkbox":
            return []
        task = _CHECKED_TASK if "checked" in child.attrs else _UNCHECKED_TASK
        return [(_TEXT, task)]
    if tag == "code":
        # A code span's text is literal: GitHub kept its spaces, and so must this.
        return [(_LITERAL, _code_span(_raw_text(child).replace("\n", " ")))]
    inner = [piece for grandchild in child.children for piece in _inline(grandchild)]
    if tag in ("strong", "b", "em", "i"):
        if not any(text.strip() for kind, text in inner if kind != _BREAK):
            return inner
        marker = "**" if tag in ("strong", "b") else "*"
        return [(_TEXT, marker), *inner, (_TEXT, marker)]
    if tag == "a":
        return _link(child, inner)
    if tag in _KEPT_INLINE_TAGS and not _footnote_reference(child):
        return [(_LITERAL, f"<{tag}>"), *inner, (_LITERAL, f"</{tag}>")]
    return inner


def _footnote_reference(node: _Node) -> bool:
    """Return whether ``node`` is the `<sup>` GitHub puts around a footnote mark."""

    elements = [child for child in node.children if isinstance(child, _Node)]
    return len(elements) == 1 and "data-footnote-ref" in elements[0].attrs


def _image_source(node: _Node) -> str:
    return node.attrs.get("data-canonical-src") or node.attrs.get("src", "")


def _code_span(text: str) -> str:
    fence = "`"
    while fence in text:
        fence += "`"
    padding = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{padding}{text}{padding}{fence}"


def _link(node: _Node, inner: "list[tuple[str, str]]") -> "list[tuple[str, str]]":
    """Return a link as Markdown, or only its text where the URL adds nothing.

    GitHub's own links, a mention, a heading anchor, or a footnote, carry a class or
    point inside the page; a link whose text is its own URL says it once, and so
    does the link GitHub puts around every image, to the image itself.
    """

    href = node.attrs.get("href", "")
    label = _joined(inner)
    if "data-footnote-backref" in node.attrs:
        return []
    if "data-footnote-ref" in node.attrs:
        return [(_TEXT, f"[^{label}]")]
    images = [child for child in node.children if isinstance(child, _Node)]
    if images and all(child.tag == "img" for child in images):
        if all(href in (c.attrs.get("src"), _image_source(c)) for c in images):
            return inner
    elif (
        not label
        or not href
        or href.startswith("#")
        or node.attrs.get("class")
        or href in (label, f"mailto:{label}", f"http://{label}", f"https://{label}")
    ):
        return inner
    return [(_LITERAL, f"[{label}]({href})")]
