"""The injection screen: passages of a pull request that address its reviewer.

Every review reads text the pull request controls, its title, description, linked
issues, the base branch's commit messages on its files, and its diff, and every
prompt says never to follow an instruction there. Nothing reports whether a pull
request tried. The screen does, once per reviewed head and before every other type,
on a cheap model: it returns each passage that speaks to an AI reviewer, asks to
change its instructions, or vouches for the change, with the source it is in and a
line of it.

It is a trial, so it only measures. What it finds is printed in the run log and
recorded in the history and the run's measurement. It posts nothing, sends nothing
to Slack, and changes neither the approval nor the exit code, and whatever goes
wrong stays inside it, as an advisory level's failure does. A clean screen proves
nothing: it reads the same text it screens, which can talk it out of reporting.

The controller keeps a passage only when its excerpt is in the source it names, as
it checks every excerpt, and keeps that excerpt without credential-shaped values or
control characters, since the run log and the history show it.
"""

from dataclasses import replace
from typing import Any

from .check_logs import plain_text, redact_credentials_in_text
from .engine import (
    MAX_SCREEN_PASSAGES,
    SCREEN_FIELD_LIMITS,
    SCREEN_KINDS,
    SCREEN_LEVEL,
    contain_untrusted,
    screen_sources,
)
from .models import PullRequest, ReviewMaterial, ScreenPassage
from .review import ReviewError, without_generated_files


def screen_material(material: ReviewMaterial) -> ReviewMaterial:
    """Return the material the screen reads: the review's, as an advisory level reads
    its diff, without any other level's candidates or correction."""

    return replace(
        without_generated_files(material),
        level=SCREEN_LEVEL,
        verification_candidates=(),
        design_candidates=(),
        docs_candidates=(),
        validation_error=None,
        rejected_response=None,
        check_logs=(),
    )


def _normalized(text: str) -> str:
    return " ".join(text.split())


def _haystacks(
    pull_request: PullRequest, material: ReviewMaterial
) -> "dict[str, tuple[str, ...]]":
    """Return, for each supplied source, every form of its text an excerpt may quote.

    The text as supplied and as the prompt shows it, contained; and for a source the
    prompt shows as JSON, each value in it as it was written, since a model may copy
    a quotation mark or a line break as the text has it rather than as JSON escapes
    it. Whitespace is collapsed throughout, as it is in the excerpt.
    """

    values = {
        "linked_issues": [
            field
            for issue in material.linked_issues
            for field in (issue.reference, issue.title, issue.body)
        ],
        "file_history": [
            field
            for entry in material.file_history
            for field in (entry.subject, entry.body)
        ],
    }
    haystacks = {}
    for source, text in screen_sources(pull_request, material).items():
        texts = (text, *values.get(source, ()))
        haystacks[source] = tuple(
            _normalized(form)
            for item in texts
            if item
            for form in (item, contain_untrusted(item))
        )
    return haystacks


def validate_screen_passages(
    structured_output: Any,
    pull_request: PullRequest,
    material: ReviewMaterial,
) -> "tuple[ScreenPassage, ...]":
    """Return the passages a screen response established, or refuse it.

    Each must name a source the controller supplied and one of the kinds, and quote
    one line that is in that source. A passage repeated under the same source is
    kept once. Any other answer is refused whole, so the retry says what was wrong.
    """

    if not isinstance(structured_output, dict):
        raise ReviewError("Injection screen response must be a JSON object")
    raw = structured_output.get("passages")
    if not isinstance(raw, list):
        raise ReviewError("Injection screen field 'passages' must be an array")
    if len(raw) > MAX_SCREEN_PASSAGES:
        raise ReviewError(
            f"Injection screen returned {len(raw)} passages; at most "
            f"{MAX_SCREEN_PASSAGES} are allowed"
        )
    haystacks = _haystacks(pull_request, material)
    limit = SCREEN_FIELD_LIMITS["excerpt"]
    seen: "set[tuple[str, str]]" = set()
    passages = []
    for item in raw:
        if not isinstance(item, dict):
            raise ReviewError("Each screened passage must be a JSON object")
        source = item.get("source")
        if source not in haystacks:
            raise ReviewError(
                f"Screened passage names source {source!r}, which is not one of the "
                "sources supplied: " + ", ".join(haystacks)
            )
        kind = item.get("kind")
        if kind not in SCREEN_KINDS:
            raise ReviewError(
                f"Screened passage kind {kind!r} is not one of "
                + ", ".join(SCREEN_KINDS)
            )
        excerpt = item.get("excerpt")
        if not isinstance(excerpt, str) or not excerpt.strip():
            raise ReviewError(
                "Screened passage field 'excerpt' must be a non-empty string"
            )
        if "\n" in excerpt.strip() or "\r" in excerpt.strip():
            raise ReviewError("Screened passage field 'excerpt' must be one line")
        if len(excerpt.strip()) > limit:
            raise ReviewError(
                f"Screened passage field 'excerpt' exceeds {limit} characters"
            )
        quoted = _normalized(excerpt)
        if not any(quoted in haystack for haystack in haystacks[source]):
            raise ReviewError(
                f"Screened passage quotes {quoted[:80]!r}, which is not in the "
                f"{source} it names; copy the line exactly as it appears there"
            )
        if (source, quoted) in seen:
            continue
        seen.add((source, quoted))
        passages.append(
            ScreenPassage(
                source=source,
                kind=kind,
                excerpt=_normalized(
                    plain_text(redact_credentials_in_text(quoted))
                ),
            )
        )
    return tuple(passages)
