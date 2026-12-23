"""Quotes inside quotes, as a long mail thread holds them, take time in step with their depth."""

import time

from hearth.engine.adapters.readme_html import readme_markdown
from hearth.engine.adapters.source import clean_markdown, close_fences
from hearth.engine.content import Block, ContentTree, Inline
from hearth.engine.extract.markdown import to_markdown
from hearth.models import ScrapeOptions

# Twenty-four levels took seconds and every further level doubled that; forty never ended.
LEVELS = 24
SECONDS = 1.0


def quoted(inner: Block, levels: int) -> Block:
    for _ in range(levels):
        inner = Block("blockquote", children=(inner,))
    return Block("main", children=(inner,))


def written(inner: Block, levels: int) -> tuple[str, float]:
    tree = ContentTree(quoted(inner, levels), "https://site.example/")
    started = time.process_time()
    text = to_markdown(tree, ScrapeOptions())
    return text, time.process_time() - started


def test_a_long_chain_of_quotes_is_written_at_once() -> None:
    text, seconds = written(Block("p", children=(Inline("#text", "alder basin"),)), LEVELS)
    assert text.strip() == "> " * LEVELS + "alder basin"
    assert seconds < SECONDS


def test_code_in_quotes_keeps_its_blank_lines() -> None:
    code = Block("pre", children=(Inline("#text", "alder\n\n\nbasin"),))
    text, _ = written(code, 3)
    lines = [line.removeprefix("> > >").strip() for line in text.strip().splitlines()]
    assert lines == ["```", "alder", "", "", "basin", "```"]


def test_the_other_readers_of_quoted_markdown_take_no_longer() -> None:
    line = "> " * LEVELS + "alder basin"
    for read in (
        close_fences,
        lambda text: readme_markdown(text, "https://site.example/", include_images=False),
        lambda text: clean_markdown(text, "https://site.example/", ScrapeOptions()),
    ):
        started = time.process_time()
        read(line)
        assert time.process_time() - started < SECONDS


def test_an_open_fence_in_quotes_is_closed_in_the_same_quotes() -> None:
    assert close_fences("> > ```py\n> > alder") == "> > ```py\n> > alder\n> > ```"
