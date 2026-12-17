import pytest

from hearth.engine import Engine

pytestmark = pytest.mark.browser


async def test_rows_behind_a_show_control_are_read_but_a_navigation_box_stays_closed(
    fixture_server: str,
) -> None:
    async with Engine() as engine:
        result = await engine.scrape_with_artifact(fixture_server + "/collapsed-table")
    text = result.document.markdown
    assert result.document.status == "ok", result.document.error
    assert "| History of expansion |" in text
    assert "| 1990 | 12 |" in text and "| 2005 | 15 |" in text
    assert "show" not in text.lower()
    assert "Westquay" not in text
