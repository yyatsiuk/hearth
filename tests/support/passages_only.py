"""Passage replies without the page's opening or a short page shown whole."""

import pytest


def passages_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """For a test of how passages are chosen; test_reply_opening.py covers the opening."""
    monkeypatch.setattr("hearth.output.document.passages.applies", lambda doc: False)
