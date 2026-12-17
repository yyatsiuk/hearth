"""A page its scripts turned into an error screen is read as the server sent it.

article-medium-airbnb, 2026-11-19: Chrome showed "something went wrong" (HTTP 200) while
the response held the article. The pages here are made up.
"""

from datetime import UTC, datetime
from pathlib import Path

from hearth.engine.direct.client import RawResource
from hearth.engine.direct.served_html import served_reading
from hearth.engine.result import ScrapeResult
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.evalkit.cases import Case
from hearth.evalkit.runner import _save_capture, replay
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.document import render_header

URL = "https://blog.example/posts/ledger-retries"
SENTENCE = "Every retry of a payment carries the key of its first attempt, so it is applied once."
ARTICLE = (
    "<html><head><title>Ledger retries</title></head><body><main><h1>Ledger retries</h1>"
    + "".join(f"<p>{SENTENCE} (attempt {i})</p>" for i in range(6))
    + "</main></body></html>"
)
SCREEN = (
    "<html><head><title>Blog</title></head><body><main><h1>500</h1>"
    "<p>Sorry, something went wrong on our end. Reload the page or read another post.</p>"
    "</main></body></html>"
)
NOW = datetime(2026, 11, 19, tzinfo=UTC)


def _raw(body: str, status: int = 200) -> RawResource:
    return RawResource(URL, URL, status, {"content-type": "text/html"}, body.encode(), NOW)


def _screen(status: int = 200, kind: str = "error_page", result: str = "error") -> Document:
    block = BlockInfo(
        kind=kind,
        evidence=f'The page says "something went wrong" (HTTP {status})',
        suggestion="Try later if the site recovers.",
    )
    return Document(
        url=URL, final_url=URL, status=result, block=block, http_status=status, fetched_at=NOW
    )  # type: ignore[arg-type]


def test_an_error_screen_over_a_response_holding_the_page_reads_the_response() -> None:
    document = served_reading(_screen(), _raw(ARTICLE), ScrapeOptions())
    assert document is not None and document.ok
    assert SENTENCE in document.markdown and document.tier == "browser"
    assert document.meta["html_source"] == "served_html"
    assert "script_error_screen" in document.diagnostics.warnings
    header = render_header(document)
    assert "Chrome showed an error screen once the page's scripts ran" in header
    assert 'the page says "something went wrong" (HTTP 200)' in header


def test_the_error_stands_when_the_response_does_not_hold_the_page() -> None:
    options = ScrapeOptions()
    # The site is down: the response is the error too.
    assert served_reading(_screen(), _raw(SCREEN), options) is None
    # A short response, an error status, or a rendered result that is no error screen.
    assert served_reading(_screen(), _raw(f"<p>{SENTENCE}</p>"), options) is None
    assert served_reading(_screen(), _raw(ARTICLE, status=503), options) is None
    assert served_reading(_screen(status=500), _raw(ARTICLE), options) is None
    assert (
        served_reading(_screen(kind="error_page", result="not_found"), _raw(ARTICLE), options)
        is None
    )
    assert served_reading(_screen(kind="http_error"), _raw(ARTICLE), options) is None


def test_eval_replay_reads_the_saved_response_of_an_error_screen(tmp_path: Path) -> None:
    case = Case.model_validate(
        {"id": "article-ledger", "category": "article", "url": URL, "expect": "ok",
         "needles": [SENTENCE]}
    )  # fmt: skip
    text = Node("#text", text="Sorry, something went wrong on our end.", rect=Rect(0, 0, 600, 20))
    root = Node(
        "html",
        children=(
            Node(
                "body",
                rect=Rect(0, 0, 800, 600),
                children=(Node("p", rect=Rect(0, 0, 600, 20), children=(text,)),),
            ),
        ),
    )
    snapshot = PageSnapshot(url=URL, final_url=URL, root=root, http_status=200, title="Blog")
    served = served_reading(_screen(), _raw(ARTICLE), ScrapeOptions())
    assert served is not None
    _save_capture(case, ScrapeResult(served, snapshot, raw=_raw(ARTICLE)), tmp_path)
    assert SENTENCE in replay(case, tmp_path).markdown
