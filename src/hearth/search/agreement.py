"""The results the first engines to answer agree on, before the search is complete.

docs/DESIGN.md section 10, Evidence for a question. A search waits for its slowest engine;
an `evidence` call can begin reading the pages that engines already agree on while the
others answer. A page some engines rank near the top is very likely near the top of the
final order, which counts engines that list a page (fusion.py, ranker.py).
"""

from collections.abc import Sequence

from hearth.search.fusion import EngineList, ranked_urls
from hearth.search.parsing import SiteFilter


def agreed(
    lists: Sequence[EngineList],
    *,
    top: int,
    engines: int,
    site: str | SiteFilter | None = None,
) -> tuple[str, ...]:
    """Pages within the first `top` of at least `engines` lists, in the formula's order.

    The URLs are fusion's canonical ones, as the final results carry them.
    """
    return tuple(
        url
        for url, ranks in ranked_urls(lists, site)
        if sum(rank <= top for rank in ranks) >= engines
    )
