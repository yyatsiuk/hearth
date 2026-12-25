"""What the watcher never offers: a page without its text, and a page giving way to another."""

from types import SimpleNamespace
from typing import Any

import pytest

from hearth.engine.browser import early_reading
from hearth.engine.browser.early_reading import _Standing, _Watch
from hearth.models import BlockInfo, Document
from tests.support.early_calls import ANSWER, page


def _watch(offered: list[Document], *, replacing: bool = False) -> _Watch:
    opened: Any = SimpleNamespace(
        options=None, reader=SimpleNamespace(activity=SimpleNamespace(replacing=replacing))
    )
    slot: Any = SimpleNamespace(stands=lambda document: "the passage", offer=offered.append)
    return _Watch(opened, None, slot)


@pytest.mark.parametrize("empty", [True, False])
async def test_a_page_that_would_end_without_text_does_not_stand(
    monkeypatch: pytest.MonkeyPatch, empty: bool
) -> None:
    document = page(ANSWER)
    if empty:
        block = BlockInfo(kind="not_rendered", evidence="Only menus.", suggestion="Retry.")
        document = document.model_copy(update={"status": "error", "block": block})

    async def read(self: _Watch) -> tuple[Document, None]:
        return document, None

    monkeypatch.setattr(_Watch, "_read", read)
    assert (await _watch([])._ask() is None) is empty


@pytest.mark.parametrize(
    ("notice", "stands"),
    [
        ("This article continues for subscribers.", False),
        ("The rest of this story is available to subscribers only.", False),
        ("The ferry company calls regular travellers subscribers.", True),
    ],
)
async def test_a_page_that_ends_for_subscribers_does_not_stand(
    monkeypatch: pytest.MonkeyPatch, notice: str, stands: bool
) -> None:
    async def read(self: _Watch) -> tuple[Document, None]:
        return page(f"{ANSWER}\n\n{notice}"), None

    monkeypatch.setattr(_Watch, "_read", read)
    assert (await _watch([])._ask() is not None) is stands


@pytest.mark.parametrize("replacing", [True, False])
async def test_a_page_giving_way_to_another_is_not_offered(
    monkeypatch: pytest.MonkeyPatch, replacing: bool
) -> None:
    monkeypatch.setattr(early_reading, "with_outside_text", lambda document, *_: document)
    offered: list[Document] = []
    snapshot: Any = None
    await _watch(offered, replacing=replacing)._offer(
        _Standing("the passage", page(ANSWER), snapshot)
    )
    assert bool(offered) is not replacing
