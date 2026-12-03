"""Rows a question names by a key in any cell: a name, a symbol, a code or a date.

The label column is not the only key a reader uses. A question naming eight companies
got the four whose ticker it also named from Wikipedia's S&P 500 list; Copart, Kroger
and Dollar General were named by their names, in the second column (2026-11-26). A cell
is a key only when no other row of its column holds the same value: "King" is the
county of dozens of rows on dor.wa.gov's rate table and names none of them.
"""

import re
from collections import Counter
from collections.abc import Callable, Sequence

from hearth.answers.passages.table_headers import NUMBER_CELL

type Words = Callable[[str], tuple[str, ...]]

_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
_DATE = re.compile(rf"(?<= )(?:{_MONTHS}) \d{{1,2}} (?:19|20)\d{{2}}(?= )")
_MIN_LEAD = 4  # a first word this long can name a row ("Okta" of "Okta, Inc.")
DATE_KEY = 13.5  # the strength of a full date found in a cell: above any name match


def _key_value(cell: str) -> bool:
    # Amounts and rates are values, not names: "0.35%" in many rows names nothing.
    return bool(cell.strip()) and not ("$" in cell or "%" in cell or NUMBER_CELL.fullmatch(cell))


def key_rows(
    rows: Sequence[Sequence[Sequence[str]]],
    label: int,
    words: Words,
    phrase: str,
    names: frozenset[str],
) -> dict[int, tuple[float, frozenset[str]]]:
    """Row positions named by a key cell, with a label-match strength and the words named.

    `rows` holds each row's lines as cells (a row can carry continuation lines);
    `phrase` is the question's words, space separated and padded, as the row-label match
    reads it; `names` are the words it writes as names, codes or numbers. Only those
    key a row: "object" in a Python-to-JSON type table, or "cache" leading a cell, is
    an ordinary word, and such matches replaced whole pages on the public pairs.
    """
    lines = [(i, line) for i, row in enumerate(rows) for line in row]
    columns = max((len(line) for _, line in lines), default=0)
    whole: list[Counter[tuple[str, ...]]] = [Counter() for _ in range(columns)]
    lead: list[Counter[str]] = [Counter() for _ in range(columns)]
    split = [(i, line, [words(cell) for cell in line]) for i, line in lines]
    for _, _, found_cells in split:
        for j, found in enumerate(found_cells):
            whole[j][found] += 1
            if found:
                lead[j][found[0]] += 1
    dates = tuple(dict.fromkeys(_DATE.findall(phrase)))
    named: dict[int, tuple[float, frozenset[str]]] = {}
    for i, line, found_cells in split:
        for j, found in enumerate(found_cells):
            if j == label or not found or whole[j][found] > 1:
                continue
            match = _match(line[j], found, phrase, names, lead[j], dates)
            if match and match[0] > named.get(i, (0.0, frozenset()))[0]:
                named[i] = match
    return named


def _match(
    cell: str,
    found: tuple[str, ...],
    phrase: str,
    names: frozenset[str],
    lead: Counter[str],
    dates: tuple[str, ...],
) -> tuple[float, frozenset[str]] | None:
    flat = " " + " ".join(found) + " "
    value = _key_value(cell)
    if value and flat in phrase and names.issuperset(found):
        return 8.0 + min(5, len(found)), frozenset(found)
    if value and found[0] in names and len(found[0]) >= _MIN_LEAD and lead[found[0]] == 1:
        return 8.0, frozenset(found[:1])
    if matched := [d for d in dates if f" {d} " in flat]:
        # Key a period by its complete set of asked dates. Its endpoints can
        # independently identify other rows in the comparison.
        if len(matched) == 1:
            return DATE_KEY, frozenset(matched[0].split())
        return DATE_KEY, frozenset({" ".join(matched)})
    return None
