from datetime import UTC, datetime

import pytest

from hearth.engine.detect.held_back import held_back
from hearth.models import DocStats, Document

LAMP = "https://shop.example/p/oak-desk-lamp-brass/522845626"


def _page(markdown: str, *, title: str = "Shop", url: str = LAMP, **update: object) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="ok",
        http_status=200,
        title=title,
        markdown=markdown,
        stats=DocStats(words=len(markdown.split())),
        fetched_at=datetime.now(UTC),
    ).model_copy(update=update)


@pytest.mark.parametrize(
    "page",
    [
        _page("# Access Denied\n\nYou don't have permission to access this page.", title="x"),
        _page("Reference: 18.98", title="Access Denied", url="https://shop.example/"),
        _page("Menu\n\nWelcome to our store. Sign up for news."),
    ],
)
def test_a_page_that_holds_back_what_its_address_names_is_almost_empty(page: Document) -> None:
    assert held_back(page)


@pytest.mark.parametrize(
    "page",
    [
        # Short and complete: it speaks of what its address names.
        _page("# Oak desk lamp\n\n$40. In stock."),
        _page("Open Monday to Friday.", url="https://shop.example/hours"),
        _page("Log in to see the status.", url="https://status.example/products/all"),
        # It says why it is short; a person's Chrome gets the same.
        _page("We could not find it: this item is no longer available."),
        _page("Closed for maintenance."),
        # Another script than the address.
        _page("Головна сторінка нашого магазину"),
        _page("word " * 60),
        _page("Menu", tier="direct"),
        _page("Menu", content_type="pdf"),
        _page("Menu", status="error"),
        # An article about refusals is titled more than a refusal.
        _page("Notes", title="Access denied errors in oak desk lamp firmware"),
    ],
)
def test_a_good_short_page_is_not(page: Document) -> None:
    assert not held_back(page)
