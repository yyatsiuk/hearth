"""One reply works on each page once, however many times it renders the page."""

from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from hearth import reply_memo
from hearth.answers.passages import blocks as blocks_module
from hearth.models import Document
from hearth.output.batch import BATCH_CHARS, render_batch

_QUESTION = "When is the standby promoted after the queue drains?"


def page(n: int) -> Document:
    text = "".join(
        f"## Station {n}.{k}\n\n"
        + f"The relay {k} drains its queue before the standby is promoted. " * 4
        + f"\n\nSee the [log {k}](https://docs.example-forum.com/log/{n}#{k}) for the order.\n\n"
        for k in range(60)
    )
    return Document(
        url=f"https://docs.example-forum.com/guide/{n}",
        final_url=f"https://docs.example-forum.com/guide/{n}",
        status="ok",
        title=f"Guide part {n}",
        markdown=text,
        fetched_at=datetime(2026, 11, 30, tzinfo=UTC),
    )


@pytest.fixture
def parsed(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """How many times each text was split into its blocks."""
    counts: Counter[str] = Counter()
    spans = blocks_module._spans

    def counted(lines: list[str]) -> Iterator[object]:
        counts["".join(lines)] += 1
        return spans(lines)

    monkeypatch.setattr(blocks_module, "_spans", counted)
    return counts


def test_a_shortened_batch_parses_each_page_once(parsed: Counter[str]) -> None:
    docs = [page(n) for n in range(1, 5)]
    assert sum(len(d.markdown) for d in docs) > BATCH_CHARS
    render_batch(docs, 30_000, _QUESTION)
    assert [parsed[d.markdown] for d in docs] == [1, 1, 1, 1]


def test_nothing_about_a_page_is_kept_for_the_next_reply(parsed: Counter[str]) -> None:
    docs = [page(1)]
    render_batch(docs, 8000, _QUESTION)
    render_batch(docs, 8000, _QUESTION)
    assert parsed[docs[0].markdown] == 2


def test_a_reply_is_the_same_with_nothing_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    docs = [page(n) for n in range(1, 5)]
    remembered = render_batch(docs, 30_000, _QUESTION)
    monkeypatch.setattr(reply_memo, "ROOM", 0)
    forgotten = render_batch(docs, 30_000, _QUESTION)
    # The delimiters around page content carry a token of their own in every reply.
    assert _plain(remembered) == _plain(forgotten)


def _plain(reply: str) -> list[str]:
    return [line for line in reply.splitlines() if "token=" not in line]
