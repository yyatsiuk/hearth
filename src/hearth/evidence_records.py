"""The publisher records an evidence call named from the question, shown whole when small.

docs/DESIGN.md section 10, Evidence for a question. `daemon/evidence_answer.py` lists the
records `publisher_records` names first, as primary sources. Cut to passages like any page,
the Nasdaq quote record showed its last sale and lost the market cap two lines below it, and
the SEC insider report showed its header and none of its transactions (2026-11-26). Such a
record is shown whole up to `RECORD_CHARS`; a longer one keeps its first lines (a table's
header and first rows, newest first as the adapter writes them) and says how many rows it
left out. A drug label (about 30,000 characters) or a forecast of fourteen periods keeps its
opening lines, which carry the record's date, and the paragraphs that hold the question's
rarest words, in the record's order. The rest of the reply's room goes to the other sources.
"""

from __future__ import annotations

import math
import re

from hearth.evidence_official import PRIMARY_MARK
from hearth.models import SearchResult
from hearth.publisher_records import Style, style

# About what the quote record (0.8 KB) needs whole, and an insider report's first rows.
RECORD_CHARS = 2500
_SEPARATOR = re.compile(r"^\|(?:\s*:?-{3,}:?\s*\|)+\s*$")
_NOTE = "[… {} more rows of this record left out …]"
_REST = "[… the rest of this record left out …]"
_PARAGRAPHS = "[… {} more paragraphs of this record left out …]"
_TAIL = ("Record outline:", "[Publisher data]")
_PUBLISHERS = frozenset({"fda", "openfda", "nws", "usgs", "ecb"})
_STOP = frozenset(
    [
        "the",
        "and",
        "for",
        "with",
        "what",
        "which",
        "when",
        "where",
        "does",
        "did",
        "how",
        "are",
        "was",
        "were",
        "from",
        "that",
        "this",
        "about",
        "its",
        "their",
        "there",
        "any",
        "all",
        "into",
        "than",
        "then",
        "them",
        "they",
        "have",
        "has",
        "had",
        "will",
        "would",
        "can",
        "could",
        "give",
        "list",
        "show",
        "tell",
        "current",
        "latest",
    ]
)


def record_style(result: SearchResult) -> Style | None:
    """How a listing the call named from the question is shown; None for any other listing,
    including a primary source the search itself found."""
    if not result.title.startswith(PRIMARY_MARK):
        return None
    return style(result.url, result.title.removeprefix(PRIMARY_MARK))


def named_record(result: SearchResult) -> bool:
    """Whether a listing is a record the call named from the question, not any primary source."""
    return record_style(result) is not None


def record_text(result: SearchResult, text: str, size: int, question: str) -> str:
    """The record as its style shows it within `size` characters."""
    if record_style(result) == "focus":
        # The title's last part says what was asked in the record's own words: the days of a
        # forecast ("Saturday, Sunday" for "this weekend"). The rest names the record itself.
        naming, _, asked = result.title.removeprefix(PRIMARY_MARK).rpartition(" · ")
        return record_focus(text, size, f"{question} {asked}", naming)
    return record_excerpt(text, size)


def record_excerpt(text: str, size: int) -> str:
    """The record whole when it fits `size`; otherwise its first lines up to `size` and how
    many table rows were left out. A table header is never kept without a row below it."""
    if len(text) <= size:
        return text
    lines = text.splitlines()
    room = size - len(_NOTE.format(len(lines))) - 2
    kept: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) + 1 > room:
            break
        kept.append(line)
        used += len(line) + 1
    while len(kept) >= 2 and _SEPARATOR.match(kept[-1]):
        del kept[-2:]  # a header and its separator with no row under them
    left = lines[len(kept) :]
    rows = sum(
        line.startswith("|")
        and not _SEPARATOR.match(line)
        and not (n + 1 < len(left) and _SEPARATOR.match(left[n + 1]))
        for n, line in enumerate(left)
    )
    note = _NOTE.format(rows) if rows else _REST
    return "\n".join(kept).rstrip() + "\n\n" + note


def _stem(word: str) -> str:
    # "NSAIDs" in the question, "NSAID use" in the label; "warn" and "Warnings".
    word = word.removesuffix("s")
    for ending in ("ing", "ed"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)]
    return word


def _terms(text: str) -> frozenset[str]:
    words = re.findall(r"[a-z][a-z0-9-]{2,}", text.casefold())
    return frozenset(_stem(w) for w in words if w not in _STOP)


def _named(paragraph: str, asked: frozenset[str], weight: dict[str, float]) -> float:
    """A bonus for a paragraph under a section the question names ("boxed warning"): its
    words also run through every reference to that section, so they weigh little alone, and
    two labels' dosage paragraphs took the room of their boxed warnings (2026-11-26, H6)."""
    label = re.match(r"\*\*([^*]+)\*\*", paragraph)
    named = _terms(label[1]) if label else frozenset()
    # More than any paragraph can score on the other words: the named section comes first.
    return sum(weight.values()) + 1.0 if named and named <= asked else 0.0


def record_focus(text: str, size: int, question: str, naming: str = "") -> str:
    """The record whole when it fits; otherwise its opening paragraphs (title and date, up to
    the first one in bold or under a heading) and the paragraphs holding the question's
    rarest words, in record order, then how many paragraphs were left out.

    Words that name the record (in `naming`, its opening, a publisher's name) say nothing
    about which paragraph is asked for: "FDA label" picked the paragraph giving the FDA's
    phone number over the two that warn about NSAIDs (2026-11-26).
    """
    if len(text) <= size:
        return text
    paragraphs = text.split("\n\n")
    start = next(
        (i for i, p in enumerate(paragraphs) if p.startswith(("**", "## "))), len(paragraphs)
    )
    head = paragraphs[:start]
    # The outline and the publisher link close every record; they are not its content.
    body = [p for p in paragraphs[start:] if not p.startswith(_TAIL)]
    words = [_terms(p) for p in body]
    asked = _terms(question) - _terms(" ".join([naming, *head])) - _PUBLISHERS
    seen = {t: sum(t in w for w in words) for t in asked}
    # A word in half the paragraphs or more ("apixaban" in its own label) says nothing.
    weight = {t: math.log(len(body) / n) for t, n in seen.items() if 0 < n * 2 <= len(body)}
    scores = [
        sum(weight.get(t, 0.0) for t in w) + _named(p, asked, weight)
        for p, w in zip(body, words, strict=True)
    ]
    room = size - len(_PARAGRAPHS.format(len(body))) - 2 - sum(len(p) + 2 for p in head)
    chosen: set[int] = set()
    for i in sorted(range(len(body)), key=lambda i: (-scores[i], i)):
        if scores[i] <= 0 or room < 200:
            break
        if len(body[i]) + 2 > room:
            continue
        chosen.add(i)
        room -= len(body[i]) + 2
    if not chosen:
        return record_excerpt(text, size)
    kept = [*head, *(body[i] for i in sorted(chosen))]
    return "\n\n".join(kept) + "\n\n" + _PARAGRAPHS.format(len(body) - len(chosen))
