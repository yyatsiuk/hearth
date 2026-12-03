"""An error message served with HTTP 200 is a failure, not a short article."""

import pytest

from hearth.engine.detect.verdict import detect

MEDIUM_404 = (
    "PAGE NOT FOUND 404 Out of nothing, something. You can find (just about) anything on "
    "Medium — apparently even a page that doesn't exist. Maybe these stories will take you "
    "somewhere new?"
)
MEDIUM_500 = (
    "500 Apologies, but something went wrong on our end. Refresh the page, check Medium's "
    "site status, or find something interesting to read."
)


def _verdict(title: str, text: str, status: int | None = 200):
    return detect(status, {}, "https://example.com/post", title, text, "", None, rendered=True)


@pytest.mark.parametrize(
    ("title", "text", "status"),
    [
        ("Medium", MEDIUM_404, "not_found"),
        ("Medium", MEDIUM_500, "error"),
        ("Page not found · Example", "The page you were looking for is not here.", "not_found"),
        ("404 Not Found", "nginx", "not_found"),
        ("Error", "An unexpected error occurred. Please try again later.", "error"),
        ("502 Bad Gateway", "", "error"),
    ],
)
def test_error_pages_served_as_success_are_reported(title: str, text: str, status: str) -> None:
    verdict = _verdict(title, text)
    assert verdict.status == status
    assert verdict.block is not None and verdict.block.kind == "error_page"
    assert "HTTP 200" in verdict.block.evidence


@pytest.mark.parametrize(
    ("title", "text"),
    [
        # A long article that discusses an error is an article.
        ("Why we returned 404 Not Found for a week", "Postmortem of the outage. " * 80),
        # A question about the error names it in a longer title and has a real body.
        (
            "python - Flask returns 404 Not Found for a static file - Stack Overflow",
            "My route serves a file but the browser shows page not found. " * 12,
        ),
        # A short page that never claims to be an error.
        ("Changelog", "Fixed: the importer no longer reports missing files as found."),
    ],
)
def test_pages_about_errors_stay_readable(title: str, text: str) -> None:
    assert _verdict(title, text).status == "ok"


@pytest.mark.parametrize("placeholder", ["Loading ...", "Loading…", "loading", "Please wait."])
def test_a_page_left_showing_its_loading_placeholder_did_not_render(placeholder: str) -> None:
    # Redoc API references show "Loading ..." until their OpenAPI file is parsed.
    verdict = detect(
        200, {}, "https://example.com/api/", "API reference", placeholder, "", 1, rendered=True
    )
    assert verdict.status == "error"
    assert verdict.block is not None and verdict.block.kind == "not_rendered"
    assert placeholder.strip() in verdict.block.evidence


def test_loading_placeholder_in_the_main_content_beside_chrome_did_not_render() -> None:
    visible = "Docs Guides API Search Loading ... Privacy Terms"
    verdict = detect(
        200,
        {},
        "https://example.com/api/",
        "API",
        visible,
        "",
        1,
        rendered=True,
        content="  Loading ...  ",
    )
    assert verdict.status == "error"


def test_loading_words_in_real_content_stay_readable() -> None:
    text = "Loading data from the warehouse takes about two minutes."
    verdict = detect(200, {}, "https://example.com/", "Guide", text, "", 9, rendered=True)
    assert verdict.status == "ok"
