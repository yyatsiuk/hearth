"""One of Python's patterns as the text that makes Rust match the same (see gen_patterns.py)."""

from __future__ import annotations

import _sre  # type: ignore[import-not-found]
import re
import warnings
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from re import _casefix, _parser  # type: ignore[attr-defined]
from re import _constants as c

warnings.simplefilter("ignore")
WORD, SPACE, DIGIT = r"\p{L}\p{N}_", r"\s\x1c-\x1f", r"\p{Nd}"


class Hard(Exception):
    """This form cannot say it."""


@cache
def _lowered() -> dict[int, tuple[int, ...]]:
    back: dict[int, list[int]] = defaultdict(list)
    for code in range(0x110000):
        if (low := _sre.unicode_tolower(code)) != code or _sre.unicode_iscased(code):
            back[low].append(code)
    return {k: tuple(v) for k, v in back.items()}


def _same(code: int) -> set[int]:
    """What Python lets a letter of a case-blind pattern match."""
    if not _sre.unicode_iscased(code):
        return {code}
    low = _sre.unicode_tolower(code)
    group = _casefix._EXTRA_CASES.get(low, ())
    return {x for one in {low, *group} for x in _lowered().get(one, (one,))} | {code}


def _char(code: int, *, inside: bool = False) -> str:
    text = chr(code)
    if 0x21 <= code < 0x7F and not text.isalnum() and text not in "_":
        return "\\" + text if text in r"\.+*?()|[]{}^$#&-~" else text
    if 0x20 <= code < 0x7F:
        return text
    return f"\\x{{{code:x}}}"


def _ranges(codes: set[int]) -> str:
    out, run = [], sorted(codes)
    at = 0
    while at < len(run):
        end = at
        while end + 1 < len(run) and run[end + 1] == run[end] + 1:
            end += 1
        out.append(
            _char(run[at])
            if at == end
            else _char(run[at]) + ("-" if end > at + 1 else "") + _char(run[end])
        )
        at = end + 1
    return "".join(out)


CLASSES = {
    c.CATEGORY_WORD: WORD,
    c.CATEGORY_SPACE: SPACE,
    c.CATEGORY_DIGIT: DIGIT,
    c.CATEGORY_NOT_WORD: f"[^{WORD}]",
    c.CATEGORY_NOT_SPACE: f"[^{SPACE}]",
    c.CATEGORY_NOT_DIGIT: f"[^{DIGIT}]",
}


def _class(items: list[tuple[object, object]], flags: int) -> str:
    negate, codes, parts = False, set(), []
    for op, value in items:
        if op is c.NEGATE:
            negate = True
        elif op is c.LITERAL:
            codes |= _same(value) if flags & re.I else {value}  # type: ignore[arg-type]
        elif op is c.RANGE:
            low, high = value  # type: ignore[misc]
            for code in range(low, high + 1):
                codes |= _same(code) if flags & re.I else {code}
        elif op is c.CATEGORY:
            if flags & re.A:
                raise ValueError("an ASCII class")
            parts.append(CLASSES[value])
        else:
            raise ValueError(f"class item {op}")
    return f"[{'^' if negate else ''}{''.join(parts)}{_ranges(codes)}]"


class Writer:
    """One pattern in Rust's syntax. `exact` may use look-around and back-references."""

    def __init__(self, tree: _parser.SubPattern, *, exact: bool) -> None:
        self.exact, self.names = exact, {v: k for k, v in tree.state.groupdict.items()}
        self.boundary = self.dollar = False

    def seq(self, part: object, flags: int) -> str:
        return "".join(self.one(op, value, flags) for op, value in part)  # type: ignore[attr-defined]

    def one(self, op: object, value: object, flags: int) -> str:  # noqa: PLR0911, PLR0912 - one line for each kind
        if op is c.LITERAL:
            same = _same(value) if flags & re.I else {value}  # type: ignore[arg-type]
            return _char(value) if len(same) == 1 else f"[{_ranges(same)}]"  # type: ignore[arg-type]
        if op is c.NOT_LITERAL:
            return f"[^{_ranges(_same(value) if flags & re.I else {value})}]"  # type: ignore[arg-type]
        if op is c.ANY:
            return r"(?s:.)" if flags & re.S else r"[^\n]"
        if op is c.IN:
            return _class(value, flags)  # type: ignore[arg-type]
        if op is c.CATEGORY:
            return _class([(op, value)], flags)
        if op is c.BRANCH:
            return "(?:" + "|".join(self.seq(x, flags) for x in value[1]) + ")"  # type: ignore[index]
        if op is c.SUBPATTERN:
            group, add, drop, inner = value  # type: ignore[misc]
            text = self.seq(inner, (flags | add) & ~drop)
            if group is None:
                return f"(?:{text})"
            return f"(?P<{self.names[group]}>{text})" if group in self.names else f"({text})"
        if op in (c.MAX_REPEAT, c.MIN_REPEAT, c.POSSESSIVE_REPEAT):
            low, high, inner = value  # type: ignore[misc]
            text = self.seq(inner, flags)
            size = {(0, c.MAXREPEAT): "*", (1, c.MAXREPEAT): "+", (0, 1): "?"}.get((low, high))
            size = size or (
                f"{{{low}}}" if low == high else f"{{{low},{'' if high is c.MAXREPEAT else high}}}"
            )
            if op is c.POSSESSIVE_REPEAT and not self.exact:
                raise Hard
            return f"(?:{text}){size}" + {c.MIN_REPEAT: "?", c.POSSESSIVE_REPEAT: "+"}.get(op, "")
        if op is c.AT:
            return self.at(value, flags)
        if not self.exact:
            raise Hard
        if op in (c.ASSERT, c.ASSERT_NOT):
            way, inner = value  # type: ignore[misc]
            behind, holds = "" if way > 0 else "<", "=" if op is c.ASSERT else "!"
            return f"(?{behind}{holds}{self.seq(inner, flags)})"
        if op is c.GROUPREF:
            return f"(?i:\\{value})" if flags & re.I else f"(?:\\{value})"
        if op is c.GROUPREF_EXISTS:
            group, yes, no = value  # type: ignore[misc]
            return f"(?({group}){self.seq(yes, flags)}|{self.seq(no, flags) if no else ''})"
        if op is c.ATOMIC_GROUP:
            return f"(?>{self.seq(value, flags)})"
        raise ValueError(f"nothing for {op}")

    def at(self, value: object, flags: int) -> str:
        if value is c.AT_BEGINNING:
            return r"(?m:^)" if flags & re.M else r"\A"
        if value is c.AT_BEGINNING_STRING:
            return r"\A"
        if value is c.AT_END_STRING:
            return r"\z"
        if value is c.AT_END:
            if flags & re.M:
                return r"(?m:$)"
            self.dollar = True
            return r"(?=\n?\z)" if self.exact else r"\z"
        if value is c.AT_BOUNDARY:
            self.boundary = True
            return (
                rf"(?:(?<=[{WORD}])(?![{WORD}])|(?<![{WORD}])(?=[{WORD}]))" if self.exact else r"\b"
            )
        raise ValueError(f"place {value}")


def _one_char(part: object) -> bool:
    return len(part) == 1 and part[0][0] in (c.LITERAL, c.NOT_LITERAL, c.IN, c.ANY, c.CATEGORY)  # type: ignore[arg-type, index]


@dataclass(frozen=True)
class Pattern:
    key: str
    name: str
    space: str
    python: str
    flags: int
    fast: str  # "" when only fancy-regex can run it
    before: str  # what the character before the match must be: "+class", "-class" or ""
    tail: bool  # the match is group 1 of `fast`; what follows it was a look-ahead
    exact: str
    marks: int  # 1 has \b, 2 has $, 4 can match nothing
    groups: tuple[tuple[str, int], ...]


def translate(key: str, name: str, space: str, pattern: str, flags: int) -> Pattern:
    tree = _parser.parse(pattern, flags)
    flags = tree.state.flags
    if flags & (re.A | re.L):
        raise ValueError("ASCII or locale flag")
    exact = Writer(tree, exact=True)
    exact_text = exact.seq(tree, flags)
    parts, before, tail = list(tree), "", ""
    fast = Writer(tree, exact=False)
    if (
        parts
        and parts[0][0] in (c.ASSERT, c.ASSERT_NOT)
        and parts[0][1][0] < 0
        and _one_char(parts[0][1][1])
    ):
        before = ("+" if parts[0][0] is c.ASSERT else "-") + fast.seq(parts.pop(0)[1][1], flags)
    if parts and parts[-1][0] in (c.ASSERT, c.ASSERT_NOT) and parts[-1][1][0] > 0:
        op, (_, inner) = parts.pop()
        if op is c.ASSERT:
            try:
                tail = fast.seq(inner, flags)
            except Hard:
                parts.append((op, (1, inner)))
        elif _one_char(inner):
            tail = rf"(?:\z|[^{fast.seq(inner, flags)}])"
        else:
            parts.append((op, (1, inner)))
    try:
        text = fast.seq(parts, flags)
        text = f"({text})(?:{tail})" if tail else text
    except Hard:
        text, before, tail = "", "", ""
    marks = exact.boundary | 2 * exact.dollar | 4 * (tree.getwidth()[0] == 0)
    groups = tuple(sorted(tree.state.groupdict.items(), key=lambda kv: kv[1]))
    return Pattern(
        key, name, space, pattern, flags, text, before, bool(tail), exact_text, marks, groups
    )
