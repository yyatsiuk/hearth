"""Disjoint source ranges inserted under a character budget, in page order."""

from bisect import bisect_left

from hearth.passage_blocks import Block, assemble, prefix


class Budget:
    """Insert disjoint source ranges. Only the separators on either side change."""

    def __init__(self, page: tuple[Block, ...], limit: int) -> None:
        self.page = page
        self.limit = limit
        self.remaining = limit
        self.chosen: list[int] = []

    def add(self, *indices: int) -> bool:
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
