"""Which parts of a page a style sheet hides at the plain read's one screen size.

A plain response has no layout, so the reader cannot see that a league table's team cell holds a
code, a short name and a full name in sibling elements and shows one of them by width
(bundesliga.com: "B04Bayer 04Bayer 04 Leverkusen", a header "Won-Draw-LostW-D-L"), or that an
encyclopedia's hidden categories, "retrieved from" footer and coordinate downloads are not shown.
The browser read drops them through their computed `display`. This module recovers the same
answer from what the page carries: the `<style>` rules inline and in the page's linked
same-host sheets (sheets.py), for a single class, and Bootstrap's `d-none` / `d-{breakpoint}-*`
utilities. The screen is the layout-free snapshot's own: `VIEWPORT` wide, and a container as
wide as that, because every node gets the same full-width box. A bare `screen` or `all`
media query holds. A condition this module cannot evaluate (another feature, a unit other than
px, `or`, `not`) leaves its rule out, so such an element reads as before. Rules with a
compound selector, and anything a script does to the page, are not read.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

MAX_SHEET_CHARS = 2_000_000
_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_SELECTOR = re.compile(r"\.(-?[_a-zA-Z][\w-]*)(?:\[[^\]]*\])*")
_CLASS = re.compile(r"\.(-?[_a-zA-Z][\w-]*)")
# Combinators between compound selectors; the last compound is the element the rule styles.
_COMBINATOR = re.compile(r"\s*[>+~]\s*|\s+")
_DISPLAY = re.compile(r"(?:^|[;{\s])display\s*:\s*([\w-]+)\s*(!important)?\s*(?=;|$)", re.I)
_COMPARE = re.compile(r"\(\s*(min-|max-)?width\s*(<=|>=|<|>|:)\s*(\d+(?:\.\d+)?)px\s*\)", re.I)
_ANDS = re.compile(r"\s+and\s+", re.I)
_UTILITY = re.compile(r"^d-(?:(sm|md|lg|xl|xxl)-)?(none|[a-z-]+)$")
# Bootstrap's breakpoints: the smallest screen width each responsive utility applies from.
_BREAKPOINTS = {"sm": 576, "md": 768, "lg": 992, "xl": 1200, "xxl": 1400}
# MediaWiki's own screen styles hide these from every visitor who has not asked to see them.
# A first read of a wiki has no sheet yet (sheets.py), and its maintenance categories and
# "Retrieved from" line then read as the page's text.
_WIKI_HIDDEN = frozenset(("mw-hidden-cats-hidden", "printfooter"))


@dataclass(frozen=True, slots=True)
class _Rule:
    important: bool
    order: int
    hidden: bool

    @property
    def rank(self) -> tuple[bool, int]:
        return (self.important, self.order)


def _holds(prelude: str, width: float) -> bool | None:
    """Whether a media or container condition holds at `width`; None when unknown."""
    condition = prelude.strip()
    if re.search(r"\b(?:or|not)\b|,", condition, re.I):
        return None
    # Drop a media type or a container name before the first parenthesis.
    head, paren, rest = condition.partition("(")
    # A media type ("screen and") or a container name may come before the first parenthesis.
    name = re.sub(r"^(?:only\s+)?(?:screen|all)(?:\s+and)?$", "", head.strip(), flags=re.I)
    if name and not re.fullmatch(r"[\w-]+", name):
        return None
    body = paren + rest
    # A bare `screen` or `all` holds on every screen (`print` and the rest stay unknown).
    if not body.strip() and re.fullmatch(r"(?:only\s+)?(?:screen|all)", head.strip(), re.I):
        return True
    comparisons = list(_COMPARE.finditer(body))
    leftover = _ANDS.sub(" ", _COMPARE.sub("", body))
    if not comparisons or leftover.strip("() \t\n"):
        return None
    result = True
    for found in comparisons:
        prefix, operator, number = found[1] or "", found[2], float(found[3])
        if operator == ":":
            ok = width >= number if prefix.lower() == "min-" else width <= number
        else:
            ok = {
                "<=": width <= number,
                ">=": width >= number,
                "<": width < number,
                ">": width > number,
            }[operator]
        result = result and ok
    return result


def _block_end(text: str, start: int) -> int:
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    return len(text)


def _subject_classes(selector: str) -> list[str]:
    """The classes of the element a compound selector styles (its last compound)."""
    return _CLASS.findall(_COMBINATOR.split(selector.strip())[-1])


def _rules(text: str, width: float, counter: list[int]) -> Iterable[tuple[str, _Rule | None]]:
    """Single-class rules with their display, and (class, None) for a class that a compound
    rule may show: an open accordion (`.collapse.in`), a state set by script (`.js .x`)."""
    position = 0
    while position < len(text):
        brace = text.find("{", position)
        if brace < 0:
            return
        prelude = text[position:brace].strip()
        end = _block_end(text, brace)
        body = text[brace + 1 : end]
        position = end + 1
        if prelude.startswith("@"):
            name, _, condition = prelude[1:].partition(" ")
            if name.lower() in {"media", "container"} and _holds(condition, width):
                yield from _rules(body, width, counter)
            continue
        found = _DISPLAY.findall(body)
        if not found:
            continue
        value, important = found[-1]
        rule_hidden = value.lower() == "none"
        for selector in prelude.split(","):
            single = _SELECTOR.fullmatch(selector.strip())
            if single:
                counter[0] += 1
                yield single[1], _Rule(bool(important), counter[0], rule_hidden)
            elif not rule_hidden:
                for name in _subject_classes(selector):
                    yield name, None


def _utility_hidden(classes: list[str], width: float) -> bool | None:
    """Bootstrap's display utilities: the widest breakpoint at or below `width` decides."""
    best: tuple[int, bool] | None = None
    for token in classes:
        found = _UTILITY.match(token)
        if not found:
            continue
        floor = _BREAKPOINTS.get(found[1] or "", 0)
        if floor <= width and (best is None or floor >= best[0]):
            best = (floor, found[2] == "none")
    return None if best is None else best[1]


@dataclass(slots=True)
class CellStyles:
    """Style sheet text of one page; answers whether an element in a cell is hidden."""

    width: float
    sheets: list[str] = field(default_factory=list)
    _classes: dict[str, _Rule] | None = None
    # Classes some compound rule may show; their single-class `display: none` is not trusted.
    _showable: set[str] = field(default_factory=set)

    def _table(self) -> dict[str, _Rule]:
        if self._classes is None:
            table: dict[str, _Rule] = {}
            counter = [0]
            budget = MAX_SHEET_CHARS
            for sheet in self.sheets:
                budget -= len(sheet)
                if budget < 0:
                    break
                for name, rule in _rules(_COMMENT.sub("", sheet), self.width, counter):
                    if rule is None:
                        self._showable.add(name)
                    elif name not in table or rule.rank >= table[name].rank:
                        table[name] = rule
            self._classes = table
        return self._classes

    def hidden(self, class_attr: str) -> bool:
        classes = class_attr.split()
        if not classes:
            return False
        if _WIKI_HIDDEN.intersection(classes):
            return True
        utility = _utility_hidden(classes, self.width)
        if utility is not None:
            return utility
        table = self._table()
        winner = max(
            ((table[name], name) for name in classes if name in table),
            key=lambda found: found[0].rank,
            default=None,
        )
        # A class that another rule can show (a state class, a script's mark on an ancestor)
        # is shown in some state the plain read cannot know: keep the element, as before.
        return winner is not None and winner[0].hidden and winner[1] not in self._showable
