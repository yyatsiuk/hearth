"""A plain reading with an unfilled value must leave the same read to Chrome."""

import asyncio
from contextlib import nullcontext

import httpx
import pytest

from hearth.engine import Engine
from hearth.engine.http_first.checks import document_verdict
from hearth.models import ScrapeOptions
from hearth.request_context import request_scope
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import (
    ARTICLE,
    HOST,
    ON,
    Site,
    browser_document,
    trust,
)
from tests.unit.engine.test_http_first_stand_in import Slot, evidence_page


def article(markup: str) -> str:
    return ARTICLE.replace("<h1>Failover guide</h1>", markup)


@pytest.mark.parametrize(
    ("markup", "unfilled"),
    [
        ("<h2>NaN APY on a 12 month term</h2>", True),
        ("<p>Total: $NaN</p>", True),
        ("<p>Price: undefined</p>", True),
        ("<p>undefined</p>", True),
        ("<h2>undefined</h2><p>A missing variable can have this value.</p>", False),
        ("<h2>APY: NaN</h2>", True),
        ("<p>Price: <a href='/detail'>NaN</a></p>", True),
        (
            "<table><tr><th>Price</th><th>Plan</th></tr>"
            "<tr><td>NaN</td><td>Basic</td></tr></table>",
            True,
        ),
        (
            "<table><tr><th>Meaning</th><th>Term</th></tr>"
            "<tr><td>Not a number</td><td>NaN</td></tr></table>",
            False,
        ),
        ("<h2>NaN</h2><p>How floating-point arithmetic represents a missing result.</p>", False),
        ("<h2><strong>NaN</strong> APY</h2>", True),
        ("<p>Your quote is {{ }} today.</p>", True),
        ("<p>Balance: {{ }}</p>", True),
        ("<p>Balance:</p><p>{{total}}</p>", True),
        ("<h2>{{ rate }}% APY</h2>", True),
        ("<p>Amount: ${}</p>", True),
        (
            "<table><tr><th>Term</th><th>Rate</th></tr>"
            "<tr><td>6 months</td><td>NaN</td></tr></table>",
            True,
        ),
        ("<p>NaN is a numeric sentinel. The rate is undefined at zero.</p>", False),
        (
            "<table><tr><th>Term</th><th>Meaning</th></tr>"
            "<tr><td>NaN</td><td>Not a number</td></tr></table>",
            False,
        ),
        ("<p>Example: <code>A `tick` then $NaN</code>.</p>", False),
        ("<p>Example: <code>$NaN</code> or <code>{{ }}</code>.</p>", False),
        ("<pre><code>Price: undefined\n| Term | NaN |</code></pre>", False),
        ("<p>NaNette paid $45. The published rate is 4.45% APY.</p>", False),
        ("<p>See the <a href='/reference/$NaN'>format reference</a>.</p>", False),
    ],
)
def test_unfilled_value_positions(markup: str, unfilled: bool) -> None:
    doc = browser_document(HOST, article(markup))
    assert doc.ok and doc.stats.words >= 50
    assert (document_verdict(doc) == "unfilled_value") == unfilled


@pytest.mark.parametrize("door", ["single", "batch", "evidence", "public-http"])
async def test_rate_is_rendered_in_the_same_read(
    door: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = article("<h2>NaN APY on a 12 month term</h2>")
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=served))
    site.browser_html = served.replace("NaN", "4.45%")
    slot = Slot(asyncio.get_running_loop().time() + 5)
    slot.call_needs_it.set()
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        if door == "evidence":
            site.delay = 0.2  # the plain response arrives while the render is still running
        else:
            await trust(engine)
        scope = request_scope("batch") if door == "batch" else nullcontext()
        with evidence_page(slot) if door == "evidence" else scope:
            doc = await engine.scrape(
                HOST + "/rates",
                ScrapeOptions(fresh=True, browser_http=True if door == "public-http" else None),
            )
    assert doc.ok and doc.tier == "browser" and "4.45% APY" in doc.markdown
    assert "NaN" not in doc.markdown and site.renders == [HOST + "/rates"]
    assert site.requests == [HOST + "/rates"] and not slot.offers


@pytest.mark.parametrize("source", ["http_first", "http_rescue", "http"])
async def test_cached_plain_read_is_checked_for_unfilled_values(source: str) -> None:
    old = browser_document(HOST, article("<p>Price: undefined</p>")).model_copy(
        update={"meta": {"html_source": source}, "tier": "direct"}
    )
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        assert not await engine.http_first.can_reuse(old, ScrapeOptions())
        filled = old.model_copy(update={"markdown": old.markdown.replace("undefined", "$25")})
        assert await engine.http_first.can_reuse(filled, ScrapeOptions())
