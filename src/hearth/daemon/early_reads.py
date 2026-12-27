"""Answer a `scrape` with a query as soon as the passage it would answer with stands.

docs/DESIGN.md section 5, Early answers. The engine's whole read runs in one task. The reply takes
the reading the browser offers from the loading page, and the task goes on to store the finished
one (engine/ladder/finishing_reads.py).
"""

import asyncio
import re
from collections.abc import Callable
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.answers.passages.blocks import prefix
from hearth.answers.passages.own_name import asked_of
from hearth.answers.passages.ranking import lexical_matcher
from hearth.daemon.documents import for_caller
from hearth.daemon.tool_support import current
from hearth.engine.http_first.rescue import cancel_and_join
from hearth.models import Document
from hearth.output.document.passages import PassageLimits, query_selection
from hearth.reading.early_answer import EarlyAnswer, early_answer
from hearth.reading.focus import Focus, current_focus, table_export
from hearth.reading.steps import stop_task_steps
from hearth.tools.requests import ScrapeRequest

if TYPE_CHECKING:
    from hearth.daemon.documents import AdmittedEngine

# The share of the question's content words that one passage must hold. Frozen, then counted on
# 171 pages: 105 early answers, one of them on a passage that changed (2026-12-24).
_COVER = 0.3
_HEADING = re.compile(r"^ {0,3}#{1,6}\s.*$", re.M)


def standing_passage(focus: Focus, document: Document) -> str | None:
    """The best passage of the reply to `focus`, when it is one to answer with."""
    limits = PassageLimits.for_read(focus.rows, focus.limit)
    query = asked_of(document, focus.query)
    chosen, _ = query_selection(document.markdown, query, limits, "", None, None)
    match = lexical_matcher(query)
    terms = match(query).terms
    if not chosen.excerpt.matched or not terms:
        return None
    found, best = 0, None
    for block in chosen.visible:
        held = len(match(prefix(None, block) + block.text).terms & terms)
        if held > found:
            found, best = held, block.text
    # A heading alone names the answer's place; it is no answer.
    if best is None or found < _COVER * len(terms) or not re.search(r"\w", _HEADING.sub("", best)):
        return None
    return best


def _asked(body: ScrapeRequest) -> Focus | None:
    """The question of a call that may be answered early."""
    focus, call = current_focus.get(), current.get(None)
    options = body.options
    if (
        focus is None
        or focus.start
        or table_export.get() is not None
        or body.save_to is not None
        or body.browser == "connected"
        or "@" in urlsplit(body.url).netloc  # the address carries a login
        or options.screenshots
        or options.include_images
        or options.wait_for
        or call is None
        # JSON holds the whole page, so it waits for the whole page.
        or call.body.json_output
    ):
        return None
    return focus


async def read(engine: "AdmittedEngine", body: ScrapeRequest) -> Document:
    """The page for this call: finished, or as it stood when its passage did."""
    focus, finishing = _asked(body), engine.finishing
    if focus is None or finishing is None:
        return await engine.scrape(body.url, body.options)
    slot = EarlyAnswer(_judge(focus), asyncio.get_running_loop().create_future())
    token = early_answer.set(slot)
    try:
        task = asyncio.create_task(engine.scrape(body.url, body.options))
    finally:
        early_answer.reset(token)
    try:
        await asyncio.wait({task, slot.offered}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        # Before the reply the read belongs to its caller and ends with it.
        stop_task_steps(task)
        await cancel_and_join((task,))
        raise
    if task.done():
        return task.result()
    stop_task_steps(task)
    finishing.go_on(slot, task)
    return for_caller(slot.offered.result())


def _judge(focus: Focus) -> Callable[[Document], str | None]:
    return lambda document: standing_passage(focus, document)
