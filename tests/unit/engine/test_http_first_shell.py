"""A plain response that is the site's page template must never stand for the page."""

import asyncio
from datetime import UTC, datetime

import httpx
import pytest

from hearth.engine import Engine
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.checks import document_verdict, shell_plain_read
from hearth.engine.http_first.extract import read_plain
from hearth.models import Document, ScrapeOptions
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import ARTICLE, HOST, ON, Site, read, trust
from tests.unit.engine.test_http_first_stand_in import SETTINGS, Slot
from tests.unit.engine.test_http_first_stand_in import read as evidence_read

PAN = " ".join(
    "Die Bratpfanne mit hohem Rand aus geschmiedetem Eisen hält die Hitze lange und gleichmäßig"
    " und wird mit jedem Gebrauch besser."
    for _ in range(5)
)
PEN = " ".join(
    "Der Kaweco Sport Füllfederhalter aus Aluminium ist geschlossen nur zehneinhalb Zentimeter"
    " lang und schreibt mit einer Stahlfeder."
    for _ in range(5)
)
PEN_PATH = "/fuellfederhalter-kaweco-sport-aluminium-a68071/"


def page(title: str, body: str) -> str:
    head = f"<!doctype html><html><head><title>{title}</title></head>"
    return f"{head}<body><main>{body}</main></body></html>"


def reading(html: str, url: str = HOST + PEN_PATH) -> Document:
    headers = {"content-type": "text/html"}
    raw = RawResource(url, url, 200, headers, html.encode(), datetime.now(UTC))
    return read_plain(raw, ScrapeOptions())


# Manufactum's response to a request without a browser, in invented words (2026-11-30).
SHELL = page(
    "",
    "<h1>Loremi Psumloremip</h1><p>Menge</p><p>00,00 € alle Preise inkl. MwSt.</p>"
    f"<h2>Allgemeine Informationen</h2><p>{PAN}</p>",
)


@pytest.mark.parametrize(
    ("html", "url", "shell"),
    [
        pytest.param(SHELL, HOST + PEN_PATH, True, id="filler-zero-untitled"),
        pytest.param(
            page(
                "Kaweco Sport Füllfederhalter | Example Forum",
                f"<h1>Lorem ipsum</h1><p>€ 0.00</p><p>{PAN}</p>",
            ),
            HOST + "/p/123",
            True,
            id="titled-product-filler-zero",
        ),
        pytest.param(
            page("", f"<h1>Produktname</h1><p>0,00 €</p><p>{PAN}</p>"),
            HOST + PEN_PATH,
            True,
            id="no-filler-zero-untitled",
        ),
        pytest.param(
            page(
                "Lorem ipsum: where the filler text comes from",
                "<h1>Lorem ipsum</h1><p>"
                + " ".join(
                    "Printers took the filler text from Cicero and scrambled it, so lorem ipsum"
                    " reads like Latin without saying anything."
                    for _ in range(5)
                )
                + "</p>",
            ),
            HOST + "/lorem-ipsum-history",
            False,
            id="article-about-lorem-ipsum",
        ),
        pytest.param(
            page(
                "Open Field Guide",
                "<h1>Open Field Guide</h1><p>0,00 €</p><p>"
                + " ".join(
                    "The open field guide to the birds of the region is free to download and print."
                    for _ in range(6)
                )
                + "</p>",
            ),
            HOST + "/open-field-guide",
            False,
            id="free-item",
        ),
        pytest.param(
            page("", f"<h1>Kaweco Sport Füllfederhalter</h1><p>69,50 €</p><p>{PEN}</p>"),
            HOST + PEN_PATH,
            False,
            id="untitled-real-page",
        ),
        pytest.param(
            page(
                "Kaweco Sport Füllfederhalter | Example Forum",
                f"<p>Warenkorb 0,00 €</p><h1>Kaweco Sport Füllfederhalter</h1><p>69,50 €</p>"
                f"<p>{PEN}</p>",
            ),
            HOST + PEN_PATH,
            False,
            id="empty-cart-above-the-heading",
        ),
        pytest.param(
            page(
                "",
                "<h1>Захисна плівка PPF</h1><p>Бонуси: 0 грн</p><p>"
                + " ".join(
                    "Плівка захищає кузов від сколів і подряпин, її товщина двісті мікрон."  # noqa: RUF001
                    for _ in range(8)
                )
                + "</p>",
            ),
            HOST + "/zakhysna-plivka-ppf",
            False,
            id="transliterated-address-other-script",
        ),
    ],
)
def test_two_signs_of_a_template_make_a_shell(html: str, url: str, shell: bool) -> None:
    document = reading(html, url)
    assert document.ok and document.stats.words >= 50
    assert (document_verdict(document) == "placeholder") == shell


def test_a_cached_plain_shell_is_not_reused_but_a_browser_reading_is_not_judged() -> None:
    document = reading(SHELL)
    assert shell_plain_read(document)
    rendered = document.model_copy(update={"meta": {}, "tier": "browser"})
    assert not shell_plain_read(rendered)


async def test_a_trusted_host_that_serves_a_template_loses_its_trust_whatever_chrome_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=SHELL))
    # Chrome cannot read the page either: without the template rule the record would stand.
    site.browser_html = "<html><head><title>Pen</title></head><body><p>One moment.</p></body>"
    async with Engine(ON, gate=SchemeGate(), passes=None) as engine:
        await trust(engine)
        document = await read(engine, PEN_PATH)
        record = await engine.http_first.store.get(HOST)
    assert document.tier == "browser" and "Loremi" not in document.markdown
    assert site.renders == [HOST + PEN_PATH]
    assert not record.trusted and record.streak == 0


async def test_an_evidence_page_is_never_answered_by_a_template_and_the_host_starts_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=SHELL))
    site.browser_html = ARTICLE
    site.delay = 0.3  # the plain response is back long before the render
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        agreements = engine.settings.http_first.agreements
        for _ in range(agreements - 1):
            await engine.http_first.store.compared(HOST + "/seed", True, agreements)
        slot = Slot(asyncio.get_running_loop().time() + 5)
        slot.call_needs_it.set()
        document, _ = await evidence_read(engine, slot, PEN_PATH)
        record = await engine.http_first.store.get(HOST)
    assert not slot.offers and slot.declines == 1
    assert document.tier == "browser" and "promotes the standby" in document.markdown
    assert "Loremi" not in document.markdown and "00,00" not in document.markdown
    assert record.streak == 0 and not record.trusted
