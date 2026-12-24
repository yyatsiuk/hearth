"""The advice line, the frame, the no-passage notices and the conflicting-figure summary."""

import hashlib
import re
from collections.abc import Callable, Iterable, Sequence

from hearth.answers.evidence.ranking import FigureConflicts, Offer
from hearth.answers.evidence.sources import Source, sparse_listings
from hearth.answers.evidence.wording import script_notice_subject
from hearth.answers.passages.blocks import PAGE_LABEL, blocks, without_captions
from hearth.answers.passages.literal import absent_terms, asked_terms
from hearth.answers.passages.ranking import lexical_matcher
from hearth.answers.passages.scripts import missing_script_terms
from hearth.engine.detect.checks import unlock_command
from hearth.models import Document, SearchResponse
from hearth.output.document.own_chrome import own_chrome_line
from hearth.output.reply_text import _delimiters
from hearth.search.result_copies import page_key
from hearth.tools.caller import unlock_step, words


def behind_check(doc: Document) -> bool:
    """An unread page whose reader named the unlock step (engine/detect/checks.py)."""
    return not doc.ok and doc.block is not None and "`hearth unlock " in doc.block.suggestion


def unlock_note(response: SearchResponse, docs: Sequence[Document]) -> str:
    """The step that reads an unread page behind a check a person can pass.

    2026-12-10: evidence showed such pages only as `unread: [2] … blocked`, with no step,
    while scrape named the unlock tool. One window opens at a time, so one page is named.
    """
    locked = [
        (i, result.url)
        for i, (result, doc) in enumerate(zip(response.results, docs, strict=False), 1)
        if behind_check(doc)
    ]
    if not locked:
        return ""
    (first, url), rest = locked[0], locked[1:]
    run = words("ask the user to run", "run")
    note = unlock_step(f"[{first}] has a check a person can pass: {run} `{unlock_command(url)}`.")
    if rest:
        note += " Also behind checks: " + ", ".join(f"[{i}]" for i, _ in rest) + "."
    return note


def _advice(
    response: SearchResponse,
    docs: Sequence[Document],
    question: str,
    items: Sequence[Source],
    index_results: bool,
) -> str:
    # The page-specific step leads: a generic follow-up after it may be replaced.
    step = _next_step(response, docs, question, items, index_results)
    return " ".join(filter(None, (unlock_note(response, docs), offer_note(docs), step)))


def offer_note(docs: Sequence[Document]) -> str:
    """The person's own Chrome, for a named page that refused hearth's (connected_browser/offer)."""
    return next((line for doc in docs for line in own_chrome_line(doc)), "")


def _next_step(
    response: SearchResponse,
    docs: Sequence[Document],
    question: str,
    items: Sequence[Source],
    index_results: bool,
) -> str:
    scrape = words("scrape(url, query)", "hearth scrape URL --query WORDS")
    read = any(doc.ok for doc in docs)
    prefix = "Search snippets only. " if not read and any(item.snippet for item in items) else ""
    paused = any(doc.block and doc.block.kind == "rate_limited" for doc in docs)
    if any(item.unrequested for item in items):
        retry = words(
            "Use scrape(url, query) separately on unrequested addresses shown.",
            f"Unrequested URLs: {scrape}.",
        )
        return prefix + retry + (" For rate limits, wait for the reset." if paused else "")
    if paused:
        return prefix + "Use another source or come back after the rate limit resets."
    if docs and all(d.meta.get("table_lookup") == "true" for d in docs):
        return ""
    if index_results:
        return prefix + words(
            "If needed, read the snippet-only subject pages together with evidence(urls=…).",
            "Read the snippet pages: hearth evidence QUESTION --url URL (repeat --url).",
        )
    if read:
        return words(
            "Missing a fact? Use scrape(url, query) on the best source below.",
            f"Missing a fact? {scrape}.",
        )
    return prefix + (
        "If needed, try a shorter search with the publisher's wording."
        if sparse_listings(response, question)
        else words(
            "If needed, use scrape(url, query) on a promising snippet.",
            f"Follow a snippet: {scrape}.",
        )
    )


def _frame(body: str, advice: str, note: str) -> str:
    # Bind both delimiters to the exact content without using randomness or a clock.
    token = hashlib.blake2s(body.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()
    start, end = _delimiters("evidence", token)
    return "\n".join((advice, start, body, end, note)).lstrip("\n")


_NO_MATCH = "No passage shown contains all the question's keywords together."


_NO_PASSAGE = "No page passage is shown."


_SKIP_MARKER = re.compile(r"^\[… [\d,]+ words skipped …\]$", re.M)


def _notice_matcher(question: str) -> Callable[[str], bool]:
    if subject := script_notice_subject(question):
        asked = asked_terms(subject)

        def matches(passage: str) -> bool:
            visible = without_captions(passage)
            return not missing_script_terms(visible, subject, absent_terms(visible, asked))

        return matches
    match = lexical_matcher(question)
    terms = match(question).terms
    return lambda passage: terms <= match(passage).terms


def _passage_advice(pages: Iterable[tuple[str, str]], advice: str, *, read: bool) -> str:
    """Check only quoted reading content, with the headings shown beside each passage."""
    if not read:
        return advice
    matchers: dict[str, Callable[[str], bool]] = {}
    has_passages = False
    for question, page in pages:
        if question not in matchers:
            matchers[question] = _notice_matcher(question)
        matches = matchers[question]
        for block in blocks(PAGE_LABEL.sub("", _SKIP_MARKER.sub("", page)), len(page)):
            # The ranker may split one displayed paragraph into 1,000-character pieces.
            # Its source here is the paragraph from the reply, never the unquoted reading.
            content = block.source if block.kind == "prose" else block.text
            passage = "\n".join((*[h.line for h in block.path], content)).strip()
            if passage:
                has_passages = True
                if matches(passage):
                    return advice
    notice = _NO_MATCH if has_passages else _NO_PASSAGE
    # The lexical observation replaces the generic follow-up; specific next steps stay.
    return (
        notice
        if advice.startswith("Missing a fact?")
        else "\n".join(filter(None, (notice, advice)))
    )


def _figure_summary(
    conflicts: FigureConflicts,
    items: Sequence[Source],
    limit: int,
) -> tuple[str, tuple[Offer, ...]]:
    observations = []
    for field, variants in conflicts.items():
        entries = []
        for offer, value in variants.values():
            source = items[offer.source]
            medium = " snippet" if offer.snippet else ""
            when = value.when or "date unavailable"
            # Name the publisher even when its full quote cannot fit beside the summary.
            host = page_key(source.url)[0].removeprefix("www.")
            # figure_conflicts lists the body's own value first; say which one it is.
            mine = ", publisher's own page" if source.primary else ""
            entries.append((f"{value.value} ({when}, {host}{medium}{mine})", offer))
        name = "" if field in {"rate", "dividend"} else f" ({field})"
        observations.append((f"Sources differ{name} — ", entries))
    if not observations:
        return "", ()
    return _fit_conflicts(observations, limit)


def _fit_conflicts(
    observations: Sequence[tuple[str, list[tuple[str, Offer]]]], limit: int
) -> tuple[str, tuple[Offer, ...]]:
    omitted = "More conflicting values omitted (reply limit)."
    full_size = sum(
        len(header) + sum(len(entry) + 2 for entry, _ in entries)
        for header, entries in observations
    )
    clipped = full_size > limit
    if clipped and len(omitted) > limit:
        return "", ()
    limit -= len(omitted) + 1 if clipped else 0
    lines = []
    witnesses: list[Offer] = []
    for header, entries in observations:
        room = limit - len(header)
        count = 0
        for entry, _ in entries:
            cost = len(entry) + 2
            if cost > room:
                break
            room -= cost
            count += 1
        if count >= 2:
            lines.append(header + ", ".join(entry for entry, _ in entries[:count]) + ".")
            witnesses.extend(offer for _, offer in entries[:count])
            limit = room
    if clipped:
        lines.append(omitted)
    return "\n".join(lines), tuple(witnesses)
