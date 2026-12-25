"""Text a reference page shows after a click on an item's name is read; other hidden text is not."""

from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler

import pytest
from tests.support.loopback_site import serve_loopback

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import Document, ScrapeOptions

pytestmark = pytest.mark.browser

NAMES = [f"winch{n}" for n in range(1, 13)]
TEXT = {name: f"Turns {name} until the rope holds and returns the load it felt." for name in NAMES}
STYLE = "<style>.body{display:none}.open>.body{display:block}</style>"
INTRO = "<h1>Winches</h1><p>Every winch on the deck, by its name.</p>"
ROWS = "".join(
    f'<li class="row"><div class="name">{name}</div><div class="body"><p>{text}</p></div></li>'
    for name, text in TEXT.items()
)
ANCHORS = ROWS.replace('<div class="name">', '<div class="name"><a href="#at">').replace(
    '</div><div class="body">', '</a></div><div class="body">'
)


def page(rows: str, script: str) -> str:
    return (
        f"<!DOCTYPE html><title>Winches</title>{STYLE}<main>{INTRO}<ul>{rows}</ul></main><script>"
        f"const rows=[...document.querySelectorAll('.row')];{script}</script>"
    )


TOGGLE = "rows.forEach(r=>r.addEventListener('click',()=>r.classList.toggle('open')));"
ONE = (
    "rows.forEach(r=>r.addEventListener('click',()=>{const o=r.classList.contains('open');"
    "rows.forEach(x=>x.classList.remove('open'));if(!o)r.classList.add('open')}));"
)
# Shown for an instant only: no person could read it.
FLASH = (
    "rows.forEach(r=>r.addEventListener('click',()=>{r.classList.add('open');"
    "Promise.resolve().then(()=>r.classList.remove('open'))}));"
)
LEAVE = "rows.forEach(r=>r.addEventListener('click',()=>{location.href='/left'}));"
FIRST = "rows.slice(0,3).forEach(r=>r.addEventListener('click',()=>r.classList.toggle('open')));"


def acting(act: str) -> str:
    """Rows that open as they should, and do something else as well."""
    return TOGGLE + f"rows.forEach(r=>r.addEventListener('click',()=>{{{act}}}));"


DIALOG = "const d=document.createElement('div');d.setAttribute('role','dialog');d.textContent="
SENDS = {
    "/post": "fetch('/sent',{method:'POST',body:'x'})",
    "/beacon": "navigator.sendBeacon('/sent','x')",
    "/form": "document.querySelector('form').submit()",
    "/request": "document.querySelector('form').requestSubmit()",
    "/window": "window.open('/sent')",
    "/later": "setTimeout(()=>{location.href='/sent'},150)",
    "/alert": "alert('a');confirm('b');prompt('c');print()",
}
FORM = '<form action="/sent" method="post"><input name="a" value="b"></form>'
COUNT = 450
MANY = "".join(
    f'<li class="row"><div class="name">hatch{n}</div><div class="body"><p>Opens hatch number {n} '
    "for the crew on deck.</p></div></li>"
    for n in range(COUNT)
)
TOLD = "rows.forEach(r=>r.addEventListener('click',()=>fetch('/told?'+r.dataset.n)));"


def strange(name: str, body: str) -> str:
    return (
        f'<li class="row" data-n="{name}"><div class="name">Forget {name}</div>'
        f'<div class="body"><p>Removes all that {name} has kept about you until now.</p>{body}'
        "</div></li>"
    )


STRANGE = "".join(strange(name, "") for name in ("rope", "sail", "keel"))
FIELDS = "".join(strange(name, '<input name="why">') for name in ("tar", "oar", "rum"))
OUTSIDE = (
    f"<title>Winches</title>{STYLE}<nav><ul>{STRANGE}</ul></nav>"
    f'<div role="dialog"><ul>{STRANGE}</ul></div><div class="cookie-box"><ul>{STRANGE}</ul></div>'
    f"<main>{INTRO}<ul>{FIELDS}{ROWS}</ul></main><script>"
    f"const rows=[...document.querySelectorAll('.row')];{TOLD}"
    f"rows.filter(r=>!r.dataset.n).forEach(r=>r.addEventListener('click',"
    "()=>r.classList.toggle('open')));</script>"
)
SOCKET = "new WebSocket('ws://'+location.host+'/live');" + TOGGLE
# The whole row is the control, and a click takes its preview away.
PREVIEWS = "".join(
    f'<li class="row" role="button"><div class="name">{name}</div><span class="early">Preview of '
    f'what {name} does.</span><div class="body"><p>{text}</p></div></li>'
    for name, text in TEXT.items()
)
GONE = TOGGLE + (
    "rows.forEach(r=>r.addEventListener('click',()=>r.querySelector('.early').remove()));"
)
SHADOW = (
    f"<!DOCTYPE html><title>Winches</title><main>{INTRO}<div id='host'></div></main><script>"
    "const top_=document.querySelector('#host').attachShadow({mode:'open'});"
    f"top_.innerHTML=`{STYLE}<ul>{ROWS}</ul>`;const rows=[...top_.querySelectorAll('.row')];"
    f"{TOGGLE}</script>"
)
LATE = (
    "rows.forEach(r=>r.addEventListener('click',()=>"
    "setTimeout(()=>r.classList.toggle('open'),80)));"
)
SHOW = "".join(
    f"<section><h2>{name}</h2><p>Deck part {name}.</p><button>+ Show</button></section>"
    for name in NAMES[:4]
)
PAGES = {
    "/toggle": page(ROWS, TOGGLE),
    "/anchors": page(ANCHORS, TOGGLE),
    "/one": page(ROWS, ONE),
    "/late": page(ROWS, LATE),
    "/dead": page(ROWS, ""),
    "/flash": page(ROWS, FLASH),
    "/leave": page(ROWS, LEAVE),
    "/first": page(ROWS, FIRST),
    "/modal": page(ROWS, acting(DIALOG + "'Sign in to go on';document.body.append(d)")),
    "/outside": OUTSIDE,
    "/previews": page(PREVIEWS, GONE),
    "/shadow": SHADOW,
    "/socket": page(ROWS, SOCKET),
    "/many": page(MANY, TOGGLE),
    **{path: page(ROWS + FORM, acting(act)) for path, act in SENDS.items()},
    "/show": f"<title>Deck</title><main>{INTRO}{SHOW}</main>",
}
OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, timeout_s=20)
asked: list[str] = []


@pytest.fixture
def site() -> Iterator[str]:
    class Site(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGES.get(self.path, "<title>Left</title><p>Left.</p>").encode())

        def log_message(self, *args: object) -> None:
            pass

    asked.clear()
    with serve_loopback(Site) as port:
        yield f"http://127.0.0.1:{port}"


async def read(url: str) -> Document:
    async with Engine(Settings(http_first={"enabled": False}), passes=None) as engine:
        document = await engine.scrape(url, OPTIONS)
    assert document.ok, document.block
    return document


def held(document: Document) -> list[str]:
    return [name for name, text in TEXT.items() if text in document.markdown]


@pytest.mark.parametrize("path", ["/toggle", "/anchors", "/one", "/late"])
async def test_text_behind_a_click_is_read_below_its_name(site: str, path: str) -> None:
    document = await read(site + path)
    assert held(document) == NAMES
    places = [document.markdown.index(text) for text in TEXT.values()]
    assert places == sorted(places)
    assert document.final_url == site + path
    assert not [w for w in document.diagnostics.warnings if "closed" in w]


@pytest.mark.parametrize("path", ["/dead", "/flash", "/leave"])
async def test_text_a_person_cannot_bring_up_stays_out(site: str, path: str) -> None:
    document = await read(site + path)
    assert held(document) == []
    assert document.final_url == site + path
    assert NAMES[-1] in document.markdown
    assert "/left" not in asked


async def test_only_the_items_that_open_are_read(site: str) -> None:
    document = await read(site + "/first")
    assert held(document) == NAMES[:3]


@pytest.mark.parametrize("path", SENDS)
async def test_a_click_sends_nothing_and_stays_on_the_page(site: str, path: str) -> None:
    document = await read(site + path)
    assert held(document) == NAMES
    assert document.final_url == site + path
    assert "/sent" not in asked


async def test_rows_of_the_same_shape_that_are_no_items_are_not_clicked(site: str) -> None:
    document = await read(site + "/outside")
    assert [path for path in asked if path.startswith("/told?") and path != "/told?undefined"] == []
    assert held(document) == NAMES


async def test_text_a_click_takes_away_is_not_lost(site: str) -> None:
    document = await read(site + "/previews")
    assert [n for n in NAMES if f"Preview of what {n} does." not in document.markdown] == []
    assert "closed_items_unread" in " ".join(document.diagnostics.warnings)


async def test_items_in_a_shadow_root_are_named(site: str) -> None:
    document = await read(site + "/shadow")
    assert held(document) == []
    assert "closed_items_unread: 12 items" in " ".join(document.diagnostics.warnings)


async def test_nothing_is_clicked_while_the_page_holds_a_socket(site: str) -> None:
    document = await read(site + "/socket")
    assert held(document) == []
    assert "closed_items_unread" in " ".join(document.diagnostics.warnings)


async def test_a_page_that_answers_with_a_dialog_is_left_as_it_was(site: str) -> None:
    document = await read(site + "/modal")
    assert held(document) == []
    assert "Sign in to go on" not in document.markdown
    assert "closed_items_unread" in " ".join(document.diagnostics.warnings)


async def test_one_page_costs_a_bounded_number_of_clicks(site: str) -> None:
    document = await read(site + "/many")
    opened = document.markdown.count("for the crew on deck.")
    assert 0 < opened <= 400
    assert "closed_items_unread: 450 items" in " ".join(document.diagnostics.warnings)


async def test_buttons_whose_text_is_not_in_the_page_are_named(site: str) -> None:
    document = await read(site + "/show")
    assert "4 buttons “+ Show”" in " ".join(document.diagnostics.warnings)
