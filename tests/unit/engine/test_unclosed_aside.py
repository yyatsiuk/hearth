"""An aside that holds the page's main region is a wrapper left open, not a sidebar."""

from tests.unit.engine.test_extraction import md, n

BODY = " ".join(f"harbour{i}" for i in range(60))


def test_an_aside_that_wraps_the_main_region_does_not_remove_the_page() -> None:
    wrapper = n(
        "aside",
        "",
        n("nav", "", n("a", "Home", href="/"), n("a", "News", href="/news")),
        n("main", "", n("h1", "Harbour works"), n("p", BODY)),
        n("footer", "Copyright notice for the whole site"),
    )
    output = md(wrapper)
    assert "# Harbour works" in output and "harbour59" in output
    assert "Copyright" not in output and "News" not in output


def test_a_sidebar_beside_the_main_region_still_goes() -> None:
    page = n(
        "div",
        "",
        n("main", "", n("h1", "Harbour works"), n("p", BODY)),
        n("aside", "", n("p", "Related stories and offers for the reader")),
    )
    output = md(page)
    assert "harbour59" in output and "Related stories" not in output
