"""Very hard qualification for benchmark 2's rows B1-B7, on top of the hard rules in qualify.py.

A very hard candidate's recipe carries its tier. Every dial below runs only on a fresh draw,
behind the same guard as the hard rules: a recheck whose recipe already holds the frozen locator
(offset, page, code prefix, cell key, release window, start second or sheet) reads it as a hard
recheck does. B2 and B5 were lowered after calibrate_hard.py measured benchmark 1's private
cache (2026-12-10): no arXiv or NIST PDF there reached 200 pages, 1 of 15 OSTI PDFs did and the
longest Supreme Court opinion had 164.
"""

import random
from datetime import date, timedelta
from typing import Any

from evals.capability import capture, capture_hard, qualify
from evals.capability.capture import chunks
from evals.capability.network import Reject
from evals.capability.tasks import VERY_HARD

type Data = dict[str, Any]
type Releases = list[tuple[str, date, str]]

# B1: the largest share of the rendered text's eight-word runs that the plain HTML may contain
# (hard allows under a fifth), and the shortest rendered text.
JS_MAX_SHARE = 0.0
JS_MIN_RENDERED_CHARS = 1_000
# B2: the fewest pages, and the first page a task may be drawn from (one-based).
PDF_MIN_PAGES = 100
PDF_FIRST_PAGE = 51
# B3: a CSV's fewest data rows, and how many leading data rows the drawn row lies beyond. An XLSX
# fact comes from a visible sheet after the workbook's first.
CSV_MIN_ROWS = 5_000
CSV_SKIPPED_ROWS = 5_000
TABLE_MIN_ROWS = 50  # the hard rule's floor, applied to each later sheet
# B4: the fewest visible characters, and the trailing share of them the fact comes from.
LONG_PAGE_MIN_CHARS = 200_000
LONG_PAGE_TAIL = 1 / 3
# B5: the fewest visible characters, and where the code block's single text match may start.
# Lowered at the benchmark 3 pilot (2026-12-10) from 60,000 and 30,000: of 298 rendered
# documentation pages 4 met those, and a slot needed about 170 of its 200 attempts.
CODE_PAGE_MIN_CHARS = 20_000
CODE_MIN_OFFSET = 10_000
# B6: releases that must be published (by date) after the window's last day.
NEWER_RELEASES = 30
# B7: the HN frame of each video family (days back, minimum points); benchmark 1's "video" keeps
# its year at 200 points. Only new full R8 candidates use the amended floor (PROTOCOL-3).
VIDEO_FRAMES = {"video": (365, 200), "video-730": (730, 200), "video-long": (1_825, 100)}
VIDEO_MIN_SECONDS = 3_600  # exclusive
R8_MIN_SECONDS = 2_400  # exclusive
VIDEO_MAX_SECONDS = 14_400  # inclusive
VIDEO_MIN_START = 1_800

# The hard release window, as qualify.releases draws it.
WINDOW_END_GAP = timedelta(days=30)


def very_hard(recipe: Data) -> bool:
    return recipe.get("tier") == VERY_HARD


def visible(row: str, snap: Data, rng: random.Random, recipe: Data) -> Data:
    """qualify.visible with the very hard dials of B1, B4 and B5."""
    if row == "B4":
        return _long_page(snap, rng, recipe)
    if row == "B5" and "pre" not in recipe:
        _deep_code(snap, rng, recipe)
    fresh = "offset" not in recipe
    data = qualify.visible(row, snap, rng, recipe)
    if row == "B1" and fresh and recipe.get("js_rule") != "block":
        shared, total = qualify.shared_runs(snap["text"], snap["plain"])
        if len(snap["text"]) < JS_MIN_RENDERED_CHARS or not total or shared / total > JS_MAX_SHARE:
            raise Reject("plain HTML shares browser text")
    return data


def _long_page(snap: Data, rng: random.Random, recipe: Data) -> Data:
    if "offset" in recipe:
        return qualify.visible("B4", snap, rng, recipe)
    text = snap["text"]
    if len(text) < LONG_PAGE_MIN_CHARS:
        raise Reject("page below the very hard length")
    cut = len(text) - int(len(text) * LONG_PAGE_TAIL)
    recipe["offset"] = rng.randrange(cut, len(text))
    data = qualify.visible("B4", snap, rng, recipe)
    # Only the tail's blocks are offered, so the writer cannot drift back up the page.
    kept = [
        (block, locator)
        for block, locator in zip(data["blocks"], data["locators"], strict=True)
        if int(locator.removeprefix("char ")) >= cut
    ]
    if not kept:
        raise Reject("no block in the page's last third")
    return data | {
        "blocks": [block for block, _ in kept],
        "locators": [locator for _, locator in kept],
        "locator": kept[0][1],
        # The checker sees the whole page, so it can tell whether the answer is unique.
        "context_blocks": [block for _, block in chunks(text)],
    }


def _single_match(text: str, code: str) -> int | None:
    needle = code.strip()
    first = text.find(needle) if needle else -1
    if first < 0 or text.find(needle, first + 1) >= 0:
        return None
    return first


def _deep_code(snap: Data, rng: random.Random, recipe: Data) -> None:
    text = snap["text"]
    if len(text) < CODE_PAGE_MIN_CHARS:
        raise Reject("page below the very hard length")
    deep = [
        (i, heading, code)
        for i, (heading, code) in enumerate(snap["code"])
        if qualify.code_fits(code) and (_single_match(text, code) or 0) >= CODE_MIN_OFFSET
    ]
    if not deep:
        raise Reject("no qualifying code deep in the page")
    index, heading, code = rng.choice(deep)
    recipe.update(pre=index, heading=heading, prefix=code[:30])


def enough_pages(count: int) -> None:
    """The cheap page count gates a PDF before its text is extracted."""
    if count < PDF_MIN_PAGES:
        raise Reject("too few PDF pages")


def pdf(pages: list[str], ordinal: int, rng: random.Random, recipe: Data) -> Data:
    if "page" not in recipe:
        enough_pages(len(pages))
        recipe["page"] = rng.randrange(PDF_FIRST_PAGE - 1, len(pages)) + 1
    return qualify.pdf(pages, ordinal, rng, recipe)


def data_file(blob: bytes, fmt: str, url: str, rng: random.Random, recipe: Data) -> Data:
    """A very hard B3 file, or the recheck of a cell frozen on a named sheet."""
    if "sheet" in recipe:
        headers, rows = capture_hard.sheet_table(blob, recipe["sheet"])
        return _on_sheet(headers, rows, url, rng, recipe)
    if very_hard(recipe) and "key_column" not in recipe:
        if fmt == "xlsx":
            return _later_sheet(blob, url, rng, recipe)
        headers, rows = capture.table(blob, fmt)
        return _deep_row(headers, rows, url, rng, recipe)
    headers, rows = capture.table(blob, fmt)
    return qualify.data_file(headers, rows, url, rng, recipe)


def _later_sheet(blob: bytes, url: str, rng: random.Random, recipe: Data) -> Data:
    tables = {
        name: (headers, rows)
        for name, (headers, rows) in capture_hard.sheet_tables(
            blob, capture_hard.later_sheets(blob)
        ).items()
        if len(rows) >= TABLE_MIN_ROWS
        and qualify.headers_fit(headers)
        and qualify.unique_columns(headers, rows)
    }
    if not tables:
        raise Reject("no qualifying later sheet")
    recipe["sheet"] = rng.choice(list(tables))
    return _on_sheet(*tables[recipe["sheet"]], url, rng, recipe)


def _on_sheet(
    headers: list[str], rows: list[list[str]], url: str, rng: random.Random, recipe: Data
) -> Data:
    data = qualify.data_file(headers, rows, url, rng, recipe)
    sheet = recipe["sheet"]
    return data | {
        "question": f"In {url}, on sheet {sheet!r}, what is column {recipe['column']!r} for "
        f"the row where {recipe['key_column']!r} is {recipe['value']!r}?",
        "locator": f"sheet {sheet}; {data['locator']}",
    }


def _deep_row(
    headers: list[str], rows: list[list[str]], url: str, rng: random.Random, recipe: Data
) -> Data:
    if len(rows) < CSV_MIN_ROWS or len(rows) <= CSV_SKIPPED_ROWS:
        raise Reject("too few data rows")
    if not qualify.headers_fit(headers):
        raise Reject("unsuitable table")
    unique = qualify.unique_columns(headers, rows)
    if not unique:
        raise Reject("no unique key")
    # The hard rule's draw, with the row taken from beyond the skipped rows.
    k = rng.choice(unique)
    c = rng.choice([i for i in range(len(headers)) if i != k])
    row = rng.choice(rows[CSV_SKIPPED_ROWS:])
    recipe.update(key_column=headers[k], column=headers[c], value=row[k])
    return qualify.data_file(headers, rows, url, rng, recipe)


def releases(
    records: Releases, kind: str, project: str, as_of: date, rng: random.Random, recipe: Data
) -> Data:
    if "start" in recipe:
        return qualify.releases(records, kind, project, as_of, rng, recipe)
    newest = sorted((d for _, d, _ in records), reverse=True)
    if len(newest) < NEWER_RELEASES:
        raise Reject("release history too short")
    # The window must end before the 30th newest release. qualify.releases ends it at least 30
    # days before as_of, so drawing it as of 30 days after the day before that release keeps every
    # hard rule (duration, start, at least three releases, a unique token) and adds this one.
    last_end = newest[NEWER_RELEASES - 1] - timedelta(days=1)
    return qualify.releases(
        records, kind, project, min(as_of, last_end + WINDOW_END_GAP), rng, recipe
    )


def video_length(duration: int | float | str | None, *, minimum: int) -> int:
    length = int(duration or 0)
    if not minimum < length <= VIDEO_MAX_SECONDS:
        raise Reject("video duration outside range")
    return length


def video(
    info: Data, rng: random.Random, recipe: Data, *, minimum: int = VIDEO_MIN_SECONDS
) -> Data:
    if "second" not in recipe:
        length = video_length(info["duration"], minimum=minimum)
        recipe["second"] = rng.randrange(VIDEO_MIN_START, length - 59)
    return qualify.video(info, rng, recipe)
