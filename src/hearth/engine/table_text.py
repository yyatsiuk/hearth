"""Rows from a delimited body that another reader returned whole.

A CSV served at an address without a .csv name (an SDMX API's format=csvfilewithlabels) is
read by the direct, HTTP or browser reader within the inline cap. A query then selects its
rows with the same scan a .csv download gets, instead of picking text passages.
"""

import asyncio
import tempfile
from contextlib import AsyncExitStack, nullcontext
from pathlib import Path

from hearth.config import hearth_home
from hearth.engine import table_read
from hearth.engine.documents import stats
from hearth.models import Document
from hearth.read_focus import Focus
from hearth.request_budget import current_budget


def has_rows(document: Document) -> bool:
    return (
        document.ok
        and document.meta.get("delimited") == "true"
        and document.meta.get("focused_read") != "true"
    )


async def delimited_rows(
    document: Document, focus: Focus, deadline: float, slots: asyncio.Semaphore | None = None
) -> Document:
    if focus.deadline is not None:
        deadline = min(deadline, focus.deadline)
    root = hearth_home() / "run" / "tables"
    root.mkdir(parents=True, exist_ok=True)
    async with AsyncExitStack() as stack:
        if slots is not None:
            budget = current_budget.get()
            with budget.reader_queue() if budget else nullcontext():
                await stack.enter_async_context(slots)
        directory = stack.enter_context(tempfile.TemporaryDirectory(dir=root))
        path = Path(directory) / "input"
        await asyncio.to_thread(path.write_text, document.markdown, encoding="utf-8")
        result = await table_read._worker(path, focus, "utf-8", deadline, can_export=False)
    meta = {**document.meta, "focused_read": "true", "table_lookup": "true"}
    return document.model_copy(update={"markdown": result, "stats": stats(result), "meta": meta})
