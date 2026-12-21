"""A site restriction can leave the site's own navigation page in the reading slots."""

import pytest

from hearth.answers.evidence.site_order import prefer_detail
from hearth.models import SearchResult


@pytest.mark.parametrize(
    ("middle", "last", "host", "order"),
    [
        ("Welcome to Northwind", "Children turning two during a trip", "northwind.test", "acb"),
        ("Return fares for children", "Children turning two", "northwind.test", "abc"),
        ("Welcome to Northwind", "Book your trip now", "northwind.test", "abc"),
        ("Welcome to Northwind", "Children turning two", "other.test", "abc"),
        ("", "Children turning two during a trip", "northwind.test", "abc"),
    ],
)
def test_only_a_clear_match_replaces_a_generic_site_listing(
    middle: str, last: str, host: str, order: str
) -> None:
    first = SearchResult(url="https://northwind.test/a", title="Home", snippet="Welcome")
    second = SearchResult(url="https://northwind.test/b", title="Travel", snippet=middle)
    third = SearchResult(url=f"https://{host}/c", title="Help", snippet=last)
    rows = first, second, third
    query = "Northwind children turning two during a return trip"
    result = prefer_detail(rows, query, 2)
    assert "".join(row.url[-1] for row in result) == order
    assert result[0] is first
    assert prefer_detail(rows, query, 1) == rows
    assert prefer_detail(rows, query, 3) == rows
