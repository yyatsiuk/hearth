"""Do the generated patterns match what Python's `re` matches? Every pattern on made-up texts, and
on recorded strings.

The made-up texts are written from the pattern itself (so that it matches), then disturbed: marks,
joiners, separators, final newlines, the Kelvin sign, a dotless i, letters of other scripts.
Prints counts and patterns, never recorded text.
usage: patterns_check.py [--texts N] [--strings FILE] [--time] [--only NAME]
"""

from __future__ import annotations

import argparse
import pickle
import random
import re
import struct
import time
from pathlib import Path
from re import _constants as c  # type: ignore[attr-defined]
from re import _parser

import gen_patterns as g
import pattern_writer as writer
import rustlib

ODD = [
    "\u0301",
    "\ufe0f",
    "\u200d",
    "\x1c",
    "\x1f",
    "\x85",
    "\xa0",
    "\u2028",
    "\n",
    "\n\n",
    " ",
    "K",
    "\u017f",  # long s
    "\u0131",  # i without its dot
    "İ",
    "é",
    "Я",
    "ї",
    "中",
    "한",
    "²",
    "Ⅷ",
    "½",
    "‿",
    "Ⓐ",
    "\u0661",
    "_",
    "-",
    ".",
    "|",
    "`",
    "\\",
    "'",
    '"',
    "0",
    "9",
    "a",
    "Z",
    "s",
    "k",
    "i",
    "\t",
    "\r\n",
    "\u0915\u093f",
    "$",
    "€",
    "🔗",
    "¶",
]


def one(rnd: random.Random, part: object, held: dict[int, str], flags: int) -> str:
    out = []
    for op, value in part:  # type: ignore[attr-defined]
        if op is c.LITERAL:
            out.append(
                rnd.choice([chr(x) for x in sorted(writer._same(value))])
                if flags & re.I
                else chr(value)
            )
        elif op is c.NOT_LITERAL or op is c.ANY:
            out.append(rnd.choice([x for x in ODD if x != "\n"]))
        elif op is c.IN:
            out.append(inside(rnd, value, flags))
        elif op is c.BRANCH:
            out.append(one(rnd, rnd.choice(value[1]), held, flags))
        elif op is c.SUBPATTERN:
            text = one(rnd, value[3], held, flags | value[1])
            if value[0]:
                held[value[0]] = text
            out.append(text)
        elif op in (c.MAX_REPEAT, c.MIN_REPEAT, c.POSSESSIVE_REPEAT):
            low, high, inner = value
            for _ in range(rnd.randint(low, min(high, low + rnd.choice([0, 1, 1, 2, 5])))):
                out.append(one(rnd, inner, held, flags))
        elif op is c.GROUPREF:
            out.append(held.get(value, ""))
        elif op is c.ATOMIC_GROUP:
            out.append(one(rnd, value, held, flags))
        elif op is c.ASSERT and value[0] > 0 and rnd.random() < 0.7:
            out.append(one(rnd, value[1], held, flags))
        elif op is c.GROUPREF_EXISTS:
            out.append(one(rnd, value[1] if value[0] in held else value[2] or [], held, flags))
    return "".join(out)


def inside(rnd: random.Random, items: list[tuple[object, object]], flags: int) -> str:
    if items[0][0] is c.NEGATE:
        return rnd.choice(ODD)
    op, value = rnd.choice(items)
    if op is c.LITERAL:
        return (
            rnd.choice([chr(x) for x in sorted(writer._same(value))])
            if flags & re.I
            else chr(value)
        )  # type: ignore[arg-type]
    if op is c.RANGE:
        return chr(rnd.randint(*value))  # type: ignore[misc]
    held = {
        c.CATEGORY_WORD: "aZé_9Я中²",
        c.CATEGORY_SPACE: " \t\n\xa0\x1c\u2003",
        c.CATEGORY_DIGIT: "0927\u0661",
    }
    return rnd.choice(held.get(value, "-.é ,a"))  # type: ignore[arg-type]


def texts(rnd: random.Random, pattern: g.Pattern, count: int) -> list[str]:
    tree = _parser.parse(pattern.python, pattern.flags)
    out = ["", "\n"]
    while len(out) < count:
        pieces = []
        for _ in range(rnd.randint(1, 3)):
            pieces += [
                rnd.choice([*ODD, "", ""]),
                one(rnd, tree, {}, tree.state.flags),
                rnd.choice([*ODD, "", ""]),
            ]
        text = "".join(pieces)
        for _ in range(rnd.choice([0, 0, 1, 2])):
            at = rnd.randint(0, len(text))
            text = text[:at] + rnd.choice(ODD) + text[at + rnd.randint(0, 1) :]
        out.append("".join(x for x in text[:4000] if not 0xD800 <= ord(x) < 0xE000))
    return out


def packed(at: int, mode: int, held: list[str]) -> bytes:
    rows = [struct.pack("<III", at, mode, len(held))]
    for text in held:
        raw = text.encode()
        rows += [struct.pack("<I", len(raw)), raw]
    return b"".join(rows)


def python(made: re.Pattern[str], text: str) -> list[int]:
    found = list(made.finditer(text))
    out = [len(found)]
    for m in found:
        out.append(1 + made.groups)
        for i in range(1 + made.groups):
            out += [x if x >= 0 else 0xFFFFFFFF for x in m.span(i)]
    for m in (made.match(text), made.fullmatch(text)):
        out.append(1 + m.end() if m else 0)
    return out


def rows(got: list[int], count: int) -> list[list[int]]:
    """Rust's one list of numbers, cut into the row of each text."""
    out, place = [], 0
    for _ in range(count):
        start, place = place, place + 1
        for _ in range(got[start]):
            place += 1 + 2 * got[place]
        place += 2
        out.append(got[start:place])
    return out


def agrees(at: int, p: g.Pattern, compiled: re.Pattern[str], held: list[str], made_up: int) -> bool:
    """Whether Rust answers as Python does; the shortest text on which it does not is shown."""
    try:
        raw = rustlib.call("patterns", packed(at, 0, held))
    except RuntimeError as why:
        print(f"{p.space}::{p.name} {str(why)[:300]}")
        return False
    got = rows(list(struct.unpack(f"<{len(raw) // 4}I", raw)), len(held))
    wrong = [
        (number, text, row, mine)
        for number, (text, mine) in enumerate(zip(held, got, strict=True))
        if mine != (row := python(compiled, text))
    ]
    if wrong:
        number, text, row, mine = min(wrong[:made_up], key=lambda w: len(w[1]))
        shown = ascii(text[:80]) if number < made_up else f"recorded text of {len(text)}"
        print(
            f"{p.space}::{p.name} {len(wrong)} of {len(held)} differ; pattern "
            f"{p.python[:120]!r} on {shown}: python {row[:12]} rust {mine[:12]} "
            f"fast={p.fast[:160]!r}"
        )
    return not wrong


def timed(at: int, p: g.Pattern, compiled: re.Pattern[str], recorded: list[str]) -> list[float]:
    """Seconds on the recorded texts: Python, the chosen engine, fancy-regex."""
    started = time.perf_counter()
    for text in recorded:
        sum(1 for _ in compiled.finditer(text))
    took = [time.perf_counter() - started]
    for mode in (1, 2):
        answer = rustlib.call("patterns", packed(at, mode, recorded))
        took.append(struct.unpack("<QQ", answer)[0] / 1e9)
    if not p.fast or max(took[1:]) > 1.5 * took[0]:
        print(
            f"  time {p.space}::{p.name} python {took[0] * 1e3:.1f} ms, chosen "
            f"engine {took[1] * 1e3:.1f}, fancy-regex "
            f"{took[2] * 1e3:.1f}{'' if p.fast else '  (fancy only)'}"
        )
    return took


def main() -> None:
    ask = argparse.ArgumentParser()
    ask.add_argument("--texts", type=int, default=400)
    ask.add_argument("--strings", type=Path)
    ask.add_argument("--time", action="store_true")
    ask.add_argument("--only", default="")
    a = ask.parse_args()
    made, _ = g.patterns()
    recorded: list[str] = pickle.loads(a.strings.read_bytes()) if a.strings else []  # noqa: S301 - our own file
    good = checked = 0
    total = [0.0, 0.0, 0.0]
    for at, p in enumerate(made):
        if a.only not in f"{p.space}::{p.name}":
            continue
        compiled = re.compile(p.python, p.flags)
        rnd = random.Random(at)  # noqa: S311 - the same texts every time
        held = texts(rnd, p, a.texts) + recorded
        good += agrees(at, p, compiled, held, a.texts)
        checked += len(held)
        if a.time and recorded:
            total = [x + y for x, y in zip(total, timed(at, p, compiled, recorded), strict=True)]
    print(
        f"{good} of {len(made) if not a.only else 'chosen'} patterns agree on {checked} "
        f"texts; all patterns on the recorded texts: python {total[0]:.2f} s, chosen "
        f"engine {total[1]:.2f}, fancy-regex {total[2]:.2f}"
    )


if __name__ == "__main__":
    main()
