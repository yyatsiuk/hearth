"""The sheets of a workbook a question names.

"Japan Current US$ 2019" on a workbook with a sheet called "Current US$" was answered with the
same rows of seven sheets, the asked one third, past the reply's limit (recorded agent runs,
2026-12-23). A sheet the question names is searched alone, and the reply says so.
"""

import re
from collections.abc import Sequence

from hearth.text.match_text import compatible

_WORD = re.compile(r"\w+(?:[-.'/\u2019]\w+)*")


def _words(text: str) -> list[str]:
    return _WORD.findall(compatible(text).casefold())


def named_sheets(titles: Sequence[str], question: str) -> tuple[str, ...]:
    """The titles the question writes out in full; () when it names none, or every one.

    A title of one word ("Total", "Data") is often a word of the question's own, so it counts
    only beside "sheet" or "tab". A title inside a longer one the question writes does not.
    """
    asked = f" {' '.join(_words(question))} "
    found: dict[str, str] = {}
    for title in titles:
        name = " ".join(_words(title))
        beside = (f" sheet {name} ", f" {name} sheet ", f" tab {name} ", f" {name} tab ")
        if (" " in name and f" {name} " in asked) or (name and any(b in asked for b in beside)):
            found[title] = name
    longest = tuple(
        title
        for title, name in found.items()
        if not any(f" {name} " in f" {other} " and name != other for other in found.values())
    )
    return longest if len(longest) < len(titles) else ()


def without(title: str, question: str, columns: Sequence[str]) -> str:
    """The question less the sheet's name; unchanged when a column has that name too."""
    name = _words(title)
    if not name or " ".join(name) in columns:
        return question
    spelled = r"\W+".join(map(re.escape, name))
    return re.sub(rf"(?<!\w){spelled}(?!\w)", " ", compatible(question), flags=re.I)
