"""A page whose markup holds its article twice shows each passage of it once.

bj.bendibao.com's renewal guide prints every section a second time further down its markup,
and a reply to "办理地点 地址 自助机" showed the block "三、自助受理机办理" twice
(2026-11-30). Only the reply leaves the second copy out; the saved page keeps it, and its
words still count as skipped.
"""

from collections import defaultdict
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block
from hearth.reply_memo import per_reply_by_identity

# A second copy of an article, not a label or a delivery line that each product card repeats
# (walmart.com's "Delivery as soon as tomorrow" under other items) nor the next apartment's
# card with the same amenities (udr.com, 2026-11-26): a run of blocks repeating an earlier run
# in the same order, across at least two of the page's sections.
_RUN_BLOCKS = 3
_RUN_SECTIONS = 2
_RUN_CHARS = 300
_EARLIER = 4


def _key(block: Block) -> tuple[str, ...]:
    # The same text under another heading is another item's (the next apartment's amenities),
    # and a table row repeated under other column headings is another table's row.
    if block.kind == "table" or not block.text.strip():
        return ()
    return (*(" ".join(h.title.split()) for h in block.path), " ".join(block.text.split()))


def repeated(page: Sequence[Block]) -> frozenset[int]:
    """The blocks of a run of sections that repeats an earlier run block for block."""
    return _repeated(tuple(page))


@per_reply_by_identity
def _repeated(page: tuple[Block, ...]) -> frozenset[int]:
    keys = [_key(block) for block in page]
    first: dict[tuple[str, ...], list[int]] = {}
    shifts: dict[int, set[int]] = defaultdict(set)  # distance back to an earlier copy
    for i, key in enumerate(keys):
        if not key:
            continue
        # The first few copies are enough: a page of one repeated line stays linear.
        for k in first.get(key, ())[:_EARLIER]:
            shifts[i - k].add(i)
        first.setdefault(key, []).append(i)
    found: set[int] = set()
    for shift, copies in shifts.items():
        run: list[int] = []
        for i in [*sorted(copies), -1]:
            if run and i == run[-1] + 1 and i - shift < run[0]:
                run.append(i)
                continue
            # A run overlapping its own original is a list of equal lines, not a copy.
            if (
                len(run) >= _RUN_BLOCKS
                and sum(len(keys[j][-1]) for j in run) >= _RUN_CHARS
                and len({page[j].path for j in run}) >= _RUN_SECTIONS
            ):
                found.update(run)
            run = [i]
    return frozenset(found)
