"""What a focused read returns: the excerpt text and the blocks it shows."""

from dataclasses import dataclass

from hearth.answers.passages.blocks import Block


@dataclass(frozen=True, slots=True)
class Excerpt:
    text: str
    matched: bool
    shown_words: int
    total_words: int
    more: tuple[str, ...]
    omitted_rows: int = 0
    omitted_items: int = 0
    outline: bool = False  # nothing matched: the text maps the page's headings
    absent: str = ""  # what the text read does not contain, of the words a question names
    note: str = ""  # how the reply was chosen, when it is not the usual way
    update_omission: str = ""
    clipped: bool = False  # A character cut can divide a single word.
    budget_limited: bool = False  # At least one ranked match did not fit.
    more_sections: int = 0  # All other matching sections, even when only four selectors fit.

    next_offset: int | None = None  # Source characters consumed by an unmatched preview.
    # The page characters of one long line, shown around the one place the question names in it.
    window: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class Selection:
    excerpt: Excerpt
    visible: tuple[Block, ...]
    earlier: tuple[str, ...] = ()
    outside_gaps: tuple[str, str] = ("", "")  # edge markers too wide to fit beside the answer
