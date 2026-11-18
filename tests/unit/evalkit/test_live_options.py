"""A live eval measures hearth itself: it never asks the paid fallback for a page."""

from pathlib import Path
from typing import ClassVar

import pytest

from hearth.evalkit import runner
from hearth.evalkit.cases import Case
from hearth.models import ScrapeOptions


class _Stop(Exception):
    pass


class _Engine:
    seen: ClassVar[list[ScrapeOptions]] = []

    def __init__(self, *, passes: None) -> None:
        # The runner must build its engine without a person's stored passes.
        assert passes is None

    async def __aenter__(self) -> "_Engine":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def scrape_with_artifact(self, url: str, options: ScrapeOptions) -> None:
        self.seen.append(options)
        raise _Stop


def _case() -> Case:
    return Case.model_validate(
        {
            "id": "docs-example",
            "url": "https://example.com",
            "category": "docs",
            "expect": "ok",
            "needles": ["hello world"],
        }
    )


async def test_capture_and_live_run_refuse_the_paid_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "Engine", _Engine)
    _Engine.seen.clear()
    with pytest.raises(_Stop):
        await runner.capture_cases((_case(),), tmp_path)
    with pytest.raises(_Stop):
        await runner.run_cases((_case(),), offline=False, label="t", root=tmp_path)
    assert len(_Engine.seen) == 2
    assert all(options.fallback is False and options.fresh for options in _Engine.seen)


async def test_public_html_eval_is_explicit_and_restricted_to_regular_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "Engine", _Engine)
    _Engine.seen.clear()
    with pytest.raises(_Stop):
        await runner.capture_cases((_case(),), tmp_path, public_html=True)
    file_case = _case().model_copy(update={"url": "https://example.com/guide.pdf"})
    with pytest.raises(_Stop):
        await runner.run_cases(
            (file_case,), offline=False, label="file", root=tmp_path, public_html=True
        )
    html_read, file_read = _Engine.seen
    assert html_read.browser_http is True and html_read.browser == "public"
    assert file_read.browser_http is False
    assert all(o.fallback is False and o.browser_recovery is False for o in _Engine.seen)
