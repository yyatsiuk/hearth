"""An XML feed or list of repeated elements reads as rows, like a JSON record list."""

from pathlib import Path

from defusedxml.ElementTree import parse as parse_xml

from hearth.models import Document
from hearth.output.document import render_document
from hearth.output.render import save_document
from tests.support.fake_engine import page

_AUTHORS = ("Ada Park", "Ben Ortiz", "Cleo Hart", "Dev Rao")


def _entry(number: int, authors: tuple[str, ...]) -> str:
    people = "".join(f"<author><name>{name}</name></author>" for name in authors)
    return (
        f"<entry><id>http://example.test/abs/2611.0000{number}v1</id>"
        f"<updated>2026-11-2{number}T10:00:00Z</updated>"
        f"<published>2026-11-1{number}T09:00:00Z</published>"
        f"<title>A study of agents, part {number}</title>"
        f"<summary>{'Agents are evaluated on many tasks. ' * 8}</summary>{people}"
        f'<link href="http://example.test/abs/2611.0000{number}v1" rel="alternate"/>'
        f'<link title="pdf" href="http://example.test/pdf/2611.0000{number}v1" rel="related"/>'
        f'<category term="cs.AI"/></entry>'
    )


def _atom(entries: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom" '
        'xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">'
        "<id>http://example.test/api/query</id><title>Query: agents</title>"
        "<updated>2026-11-26T00:00:00Z</updated>"
        "<opensearch:totalResults>37</opensearch:totalResults>"
        "<opensearch:startIndex>0</opensearch:startIndex>"
        "<opensearch:itemsPerPage>4</opensearch:itemsPerPage>"
        f"{entries}</feed>"
    )


def _doc(text: str, url: str = "https://example.test/api/query") -> Document:
    return page(url, text=text).model_copy(update={"content_type": "xml"})


def _rows(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("[")]


def test_an_atom_feed_shows_one_row_per_entry_with_the_feed_counts() -> None:
    feed = _atom("".join(_entry(i, _AUTHORS if i != 2 else _AUTHORS[:1]) for i in range(4)))
    reply = render_document(_doc(feed))
    assert "$.feed.entry: 4 of 4 records shown." in reply
    assert "The source reports 37 (feed.totalResults) in all." in reply
    assert "Paging: feed.startIndex 0, feed.itemsPerPage 4." in reply
    rows = _rows(reply)
    assert len(rows) == 4
    for i, row in enumerate(rows):
        assert row.startswith(f"[{i}] title: A study of agents, part {i} · summary: Agents are")
        assert f"id: http://example.test/abs/2611.0000{i}v1" in row
        assert f"published: 2026-11-1{i}T09:00:00Z" in row
        assert f"updated: 2026-11-2{i}T10:00:00Z" in row
    # One author is still the same field as several.
    assert "author: Ada Park, Ben Ortiz, Cleo Hart and 1 more" in rows[0]
    assert "author: Ada Park ·" in rows[2] or rows[2].endswith("author: Ada Park")


def test_a_question_leads_each_feed_row_with_the_fields_it_names() -> None:
    feed = _atom("".join(_entry(i, _AUTHORS) for i in range(3)))
    rows = _rows(render_document(_doc(feed), query="published authors"))
    assert len(rows) == 3
    for row in rows:
        labels = [pair.split(": ")[0] for pair in row.split("] ", 1)[1].split(" · ")]
        assert labels[:2] == ["published", "author"]


def test_rss_items_and_sitemap_urls_read_as_rows() -> None:
    items = "".join(
        f"<item><title>Story {i}</title><link>https://example.test/s/{i}</link>"
        f"<pubDate>Wed, 2{i} Nov 2026 08:00:00 GMT</pubDate></item>"
        for i in range(3)
    )
    rss = (
        '<rss version="2.0"><channel><title>Example news</title>'
        f"<link>https://example.test/</link><description>Daily</description>{items}"
        "</channel></rss>"
    )
    reply = render_document(_doc(rss, "https://example.test/feed.rss"))
    assert "$.rss.channel.item: 3 of 3 records shown." in reply
    assert _rows(reply)[1].startswith("[1] title: Story 1 · link: https://example.test/s/1")
    urls = "".join(
        f"<url><loc>https://example.test/p/{i}</loc><lastmod>2026-11-0{i + 1}</lastmod></url>"
        for i in range(5)
    )
    sitemap = f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    rows = _rows(render_document(_doc(sitemap, "https://example.test/sitemap.xml")))
    assert rows[4] == "[4] loc: https://example.test/p/4 · lastmod: 2026-11-05"


def test_an_xml_document_that_is_one_record_keeps_its_shape_view() -> None:
    # Atom gives a lone entry no list; the feed is one record and stays a shape.
    reply = render_document(_doc(_atom(_entry(0, _AUTHORS) + "<!-- padding -->" * 200)))
    assert "Data shape:" in reply and "records shown" not in reply


def test_an_xml_answer_saved_to_an_xml_path_is_the_body_as_received(tmp_path: Path) -> None:
    feed = _atom("".join(_entry(i, _AUTHORS) for i in range(2)))
    doc = _doc(feed)
    for name in ("x.xml", "x.atom", "x.rss"):
        saved = save_document(doc, tmp_path / name, [tmp_path])
        assert Path(saved).read_text(encoding="utf-8") == feed
        assert parse_xml(saved).getroot().tag.endswith("feed")
    assert (
        Path(save_document(doc, tmp_path / "x.md", [tmp_path]))
        .read_text(encoding="utf-8")
        .startswith("---")
    )
    reply = render_document(doc.model_copy(update={"saved_path": str(tmp_path / "x.xml")}))
    assert f"({len(feed.encode()):,} bytes, the XML body as received)" in reply
