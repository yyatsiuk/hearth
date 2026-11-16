import pytest

from hearth.engine import Engine

pytestmark = pytest.mark.browser


async def test_svg_diagrams_keep_their_labels_where_they_appear(fixture_server: str) -> None:
    async with Engine() as engine:
        doc = await engine.scrape(fixture_server + "/diagram")
    assert doc.status == "ok", doc.error
    markdown = doc.markdown
    inline = "Diagram text: Client · Gateway · Service · Database"
    image = "Diagram text: Build · Test · Release"
    assert inline in markdown and image in markdown, markdown
    # Labels sit in reading order; an icon-sized SVG contributes nothing.
    assert markdown.index("request path") < markdown.index(inline) < markdown.index("three stages")
    assert markdown.index("three stages") < markdown.index(image)
    assert "Diagram text: x" not in markdown
