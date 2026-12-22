"""Tables and hearth's own lines in a reply (DESIGN section 8, Lean replies)."""

from datetime import UTC, datetime

import pytest

from hearth.models import Diagnostics, Document
from hearth.output.batch import render_batch
from hearth.output.document import render_document
from hearth.output.lean_tables import lean_tables
from hearth.tools.caller import replying
from tests.support.fake_engine import FakeEngine, page
from tests.support.platform import ABSOLUTE_CWD
from tests.unit.test_evidence_connected import tool

URL = "https://library.example.test/articles/timber"
PADDED = (
    "Grades | prices, in one line of prose.\n\n"
    "| Grade | Price per unit |  Note |\n"
    "| :--- | ---: | --- |\n"
    "| Alder | 12 | a \\| b |\n"
    "| Birch |    | ends \\ |\n"
    "| --- | --- | --- |\n\n"
    "After the table."
)
COMPACT = (
    "Grades | prices, in one line of prose.\n\n"
    "|Grade|Price per unit|Note|\n"
    "|-|-|-|\n"
    "|Alder|12|a \\| b|\n"
    "|Birch||ends \\ |\n"
    "|---|---|---|\n\n"
    "After the table."
)


def _document(**update: object) -> Document:
    doc = Document(
        url=URL,
        final_url=URL,
        status="ok",
        markdown="alpha beta",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    return doc.model_copy(update=update)


def test_a_table_loses_its_padding_and_long_rule_and_no_cell() -> None:
    assert lean_tables(PADDED) == COMPACT
    assert lean_tables(COMPACT) == COMPACT


@pytest.mark.parametrize(
    "text",
    [
        "```\n| a | b |\n| --- | --- |\n```\n",
        "   |Version|  IHL  |   Length   |\n   +-------+-------+------------+\n",
        "| only | a row |\nprose after it\n",
        "|  Version  |  IHL  |\n|  Kind     |  TTL  |\n",
        "| a | b |\n| --- | --- | --- |\n",
        "    | a | b |\n    | --- | --- |\n",
    ],
    ids=["code", "diagram", "one-row", "rows-without-rule", "columns-differ", "indented-code"],
)
def test_text_that_is_not_a_table_stays_as_it_was(text: str) -> None:
    assert lean_tables(text) == text


def test_a_batch_reply_for_an_agent_is_lean_and_for_a_person_is_not() -> None:
    doc = _document(markdown=PADDED)
    assert "|Grade|Price per unit|Note|" in render_batch((doc,))
    with replying("cli", "batch_scrape"):
        assert "| Grade | Price per unit |  Note |" in render_batch((doc,))


async def test_an_agents_scrape_reply_has_compact_tables(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = FakeEngine({URL: page(URL, text=PADDED)})
    async with tool(monkeypatch, engine) as (http, _):
        replies = {}
        for source in ("mcp", "cli"):
            body = {"cwd": ABSOLUTE_CWD, "source": source, "arguments": {"url": URL}}
            response = await http.post("/v1/reply/tools/scrape", json=body)
            response.raise_for_status()
            replies[source] = response.json()["text"]
    assert "|Grade|Price per unit|Note|\n|-|-|-|" in replies["mcp"]
    assert "| Grade | Price per unit |  Note |" in replies["cli"]


def test_a_direct_read_that_worked_names_no_network_route() -> None:
    assert "Network route" not in render_document(_document())


@pytest.mark.parametrize(
    ("update", "line"),
    [
        (
            {"diagnostics": Diagnostics(egress="vault", egress_routes=("vault",))},
            "Network route: vault",
        ),
        (
            {"diagnostics": Diagnostics(egress="direct", egress_routes=("vault", "direct"))},
            "Network route: direct; also vault",
        ),
        ({"status": "error", "markdown": "", "error": "refused"}, "Network route: direct"),
    ],
    ids=["named", "also", "failed"],
)
def test_a_route_that_says_something_is_still_named(update: dict[str, object], line: str) -> None:
    assert line in render_document(_document(**update)).splitlines()
