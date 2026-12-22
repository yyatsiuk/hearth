"""Disjoint source ranges inserted under a character budget, in page order."""

import re
from bisect import bisect_left
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block, assemble, prefix
from hearth.reply_memo import per_reply

# A Han or Kana character is one word, as the status line counts it (engine/content.py),
# and a word of English prose is six characters with its space (the project's design
# document on 2026-11-30: 537,547 characters, 89,229 words). A Chinese page of 4,700
# characters was taken for a small page and returned whole for a question
# (bj.bendibao.com, 2026-11-30).
_WORD_CHARS = 6
_HAN_KANA = re.compile(
    "[\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f"
    "\U00020000-\U0003134f]"
)


@per_reply
def reading_size(text: str) -> int:
    """The text's length in characters of English prose of the same number of words."""
    return len(text) + (_WORD_CHARS - 1) * len(_HAN_KANA.findall(text))


def opening(group: Sequence[Block], room: int) -> tuple[Block, ...]:
    """Keep a continuous prefix with its heading paths, stopping at the exact display cost."""
    result: list[Block] = []
    for block in group:
        if not block.text:
            continue
        previous = result[-1] if result else None
        room -= len(prefix(previous, block)) + len(block.text)
        if room < 0:
            # An introduction ending in a colon needs the example or list that follows it.
            if previous and previous.text.rstrip().endswith(":"):
                result.pop()
            break
        result.append(block)
    return tuple(result)


class Budget:
    """Insert disjoint source ranges. Only the separators on either side change."""

    def __init__(
        self, page: tuple[Block, ...], limit: int, skip: frozenset[int] = frozenset()
    ) -> None:
        self.page = page
        self.limit = limit
        self.remaining = limit
        self.chosen: list[int] = []
        self.skip = skip  # never shown: a second copy of text already on the page

    def add(self, *indices: int) -> bool:
        if self.skip:
            indices = tuple(i for i in indices if i not in self.skip)
            if not indices:
                return False
        # Appending cannot reclaim an internal gap. This also makes a page of tiny
        # matching blocks cheap once its uninterrupted prefix has filled the budget.
        if self.chosen and indices[0] > self.chosen[-1]:
            first = self.page[indices[0]]
            cost = len(first.text)
            if first.path and first.path[-1] not in self.page[self.chosen[-1]].path:
                cost += len(first.path[-1].line) + 2
            if cost > self.remaining:
                return False
            pos = len(self.chosen)
        else:
            pos = bisect_left(self.chosen, indices[0])
        if pos < len(self.chosen) and indices[-1] >= self.chosen[pos]:
            # A ranked unit can surround an already reserved product price.
            merged = sorted(set(self.chosen).union(indices))
            size = len(assemble(tuple(self.page[i] for i in merged))[0])
            if size > self.limit:
                return False
            self.chosen = merged
            self.remaining = self.limit - size
            return True
        left = self.page[self.chosen[pos - 1]] if pos else None
        right = self.page[self.chosen[pos]] if pos < len(self.chosen) else None
        change = -len(prefix(left, right)) if right else 0
        for i in indices:
            block = self.page[i]
            change += len(prefix(left, block)) + len(block.text)
            left = block
        if right:
            change += len(prefix(left, right))
        if change > self.remaining:
            return False
        self.remaining -= change
        self.chosen[pos:pos] = indices
        return True
