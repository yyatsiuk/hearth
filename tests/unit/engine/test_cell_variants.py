from datetime import UTC, datetime

from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.extract import read_plain
from hearth.models import ScrapeOptions

URL = "https://example-forum.com/table"
SHEET = """
<style>
.club{container-type:inline-size}
@container (width <= 80px){.full[_ngcontent-a],.short[_ngcontent-a]{display:none!important}
  .code[_ngcontent-a]{display:inline-block}}
@container ((width < 180px) and (width > 80px)){.full{display:none!important}
  .short{display:inline-block}.code{display:none!important}}
@container (width >= 180px){.full{display:inline-block}
  .short, .code{display:none!important}}
@media (max-width: 600px){.wide{display:none}}
@media (min-width: 600px) and (orientation: portrait){.mid{display:none}}
</style>
"""
PROSE = "".join(
    f"<p>Step {i}. The operator drains the queue and checks the replica lag before "
    "promoting the standby, writing each decision into the change log.</p>"
    for i in range(6)
)


def read(body: str, head: str = SHEET) -> str:
    html = (
        f"<!doctype html><html><head><title>Table</title>{head}</head>"
        f"<body><main>{body}{PROSE}</main></body></html>"
    )
    raw = RawResource(
        URL, URL, 200, {"content-type": "text/html"}, html.encode(), datetime.now(UTC)
    )
    return read_plain(raw, ScrapeOptions()).markdown


def table(cell: str, header: str = "<span>W</span>") -> str:
    return (
        f"<table><thead><tr><th>{header}</th><th>Team</th></tr></thead>"
        f"<tbody><tr><td>1</td><td>{cell}</td></tr></tbody></table>"
    )


def wiki_footer(hidden_class: str) -> str:
    return (
        "<div class='printfooter'>Retrieved from <a href='/w/index.php?oldid=7'>a copy</a></div>"
        "<div class='catlinks'><div class='mw-normal-catlinks'>Categories: "
        "<ul><li><a href='/wiki/Category:Pumps'>Drainage pumps</a></li></ul></div>"
        f"<div class='mw-hidden-catlinks {hidden_class}'>Hidden categories: "
        "<ul><li><a href='/wiki/Category:Review'>Pages awaiting review</a></li></ul></div></div>"
    )


def test_what_a_wiki_hides_from_every_visitor_needs_no_sheet() -> None:
    markdown = read(wiki_footer("mw-hidden-cats-hidden"), head="")

    assert "Drainage pumps" in markdown
    assert "Pages awaiting review" not in markdown
    assert "Retrieved from" not in markdown


def test_a_wiki_that_shows_its_hidden_categories_keeps_them() -> None:
    markdown = read(wiki_footer("mw-hidden-cats-user-shown"), head="")

    assert "Pages awaiting review" in markdown


def test_a_cell_keeps_the_variant_the_style_sheet_shows() -> None:
    cell = (
        "<div class='club'><span _ngcontent-a class='code'>B04</span>"
        "<span class='short'>Bayer 04</span><span class='full'>Bayer 04 Leverkusen</span></div>"
    )
    text = read(table(cell))
    assert "| 1 | Bayer 04 Leverkusen |" in text
    assert "B04" not in text
    assert "Bayer 04Bayer" not in text


def test_a_utility_class_hides_a_header_variant_unless_a_breakpoint_shows_it() -> None:
    header = "<span class='d-none'>Won-Draw-Lost</span><span class='d-inline-block'>W-D-L</span>"
    text = read(table("Bayern", header), head="")
    assert "W-D-L" in text
    assert "Won-Draw-Lost" not in text
    shown = (
        "<span class='d-none d-md-block'>Won-Draw-Lost</span><span class='d-md-none'>W-D-L</span>"
    )
    text = read(table("Bayern", shown), head="")
    assert "Won-Draw-Lost" in text
    assert "W-D-L" not in text


def test_a_rule_the_reader_cannot_evaluate_hides_nothing() -> None:
    cell = "<span class='mid'>Kept</span> <span class='wide'>Also kept</span>"
    text = read(table(cell))
    assert "Kept" in text
    # max-width 600px does not hold on the 1280px screen, so `wide` is shown too.
    assert "Also kept" in text


def test_text_outside_a_cell_follows_the_style_sheet_too() -> None:
    text = read(
        "<p>Intro <span class='short'>short copy</span> <span class='full'>full copy</span></p>"
    )
    # At the plain read's screen width the sheet shows `full` and hides `short`, as Chrome does.
    assert "full copy" in text
    assert "short copy" not in text


def test_an_ordinary_cell_reads_the_same() -> None:
    text = read(table("<span class='plain'>Bayern</span>"))
    assert "| 1 | Bayern |" in text
