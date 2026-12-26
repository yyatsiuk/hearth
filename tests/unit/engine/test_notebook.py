import json
from pathlib import Path

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.engine.adapters.github import parse_blob
from hearth.engine.direct.client import DirectClient
from hearth.engine.office.notebook import notebook_markdown
from hearth.engine.router import Engine
from hearth.models import Document, ScrapeOptions
from hearth.reading.focus import focused
from tests.support.engine_defaults import SchemeGate

_BOOK = {
    "nbformat": 4,
    "nbformat_minor": 5,
    "metadata": {"language_info": {"name": "python"}},
    "cells": [
        {"cell_type": "markdown", "source": ["# Apples\n", "![d](data:image/png;base64,AAAA)"]},
        {
            "cell_type": "code",
            "source": "count = 3\nprint(count)",
            "outputs": [
                {"output_type": "stream", "name": "stdout", "text": [f"{i}\n" for i in range(40)]},
                {
                    "output_type": "display_data",
                    "data": {"image/png": "B" * 5000, "text/plain": "<Figure>"},
                },
                {"output_type": "error", "ename": "KeyError", "evalue": "'pear'"},
            ],
        },
    ],
}


def test_cells_read_in_order_with_outputs_short_and_pictures_named() -> None:
    shown = notebook_markdown(json.dumps(_BOOK))
    assert shown is not None
    assert shown.startswith("Jupyter notebook: 2 cells, python.")
    assert "# Apples\n[picture]" in shown and "base64" not in shown and "BBBB" not in shown
    assert "```python\ncount = 3\nprint(count)\n```" in shown
    assert "Output:\n\n```\n0\n1\n" in shown and "(30 more lines not shown)" in shown
    assert "[output picture: image/png]" in shown and "<Figure>" not in shown
    assert "Error output: KeyError: 'pear'" in shown


def test_an_old_format_notebook_reads_and_other_json_does_not() -> None:
    old = {
        "nbformat": 3,
        "worksheets": [{"cells": [{"cell_type": "code", "input": "x = 1", "outputs": []}]}],
    }
    assert "x = 1" in (notebook_markdown(json.dumps(old)) or "")
    assert notebook_markdown('{"cells": [1], "name": "nbformat"}') is None
    assert notebook_markdown('{"nbformat": 4, "cells": ') is None
    assert notebook_markdown("[1]") is None


def test_a_notebook_in_a_repository_reads_as_cells_unless_the_whole_file_is_asked() -> None:
    url, content = "https://github.com/a/b/blob/main/c.ipynb", json.dumps(_BOOK).encode()
    assert "```python\ncount = 3" in parse_blob(url, content, ScrapeOptions()).markdown
    assert '"nbformat"' in parse_blob(url, content, ScrapeOptions(mode="full")).markdown


async def _read(mime: str, options: ScrapeOptions, query: str | None = None) -> Document:
    gate = SchemeGate()
    served = httpx.MockTransport(
        lambda request: httpx.Response(200, json=_BOOK, headers={"Content-Type": mime})
    )
    engine = Engine(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)),
        gate=gate,
        direct=DirectClient(gate, transport=served),
    )
    try:
        with focused(query, 2000):
            return await engine.scrape("https://raw.githubusercontent.com/a/b/c.ipynb", options)
    finally:
        await engine.close()


@pytest.mark.parametrize("mime", ["text/plain", "application/x-ipynb+json"])
async def test_a_read_shows_cells_and_full_or_a_data_query_keeps_the_json(
    mime: str, tmp_path: Path
) -> None:
    doc = await _read(mime, ScrapeOptions())
    assert doc.ok and doc.content_type == "text" and "```python" in doc.markdown
    # The second and third reads come from the cache, which keeps the file's JSON.
    full = await _read(mime, ScrapeOptions(mode="full"))
    assert full.markdown.lstrip().startswith("{")
    data = await _read(mime, ScrapeOptions(), "$.cells[1].source")
    assert data.content_type == "json" and data.markdown.lstrip().startswith("{")
