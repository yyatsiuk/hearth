"""Do the joint rules (core/src/py.rs, url.rs, when.rs, joint/json.rs) agree with Python on every
character, and each function on thousands of made-up texts, addresses, numbers and dates?

usage: joint_check.py [COUNT]"""

from __future__ import annotations

import datetime
import html
import json
import random
import re
import struct
import sys
import unicodedata
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

import record
import rustlib
from patterns_check import ODD

from hearth.engine.content import content_units
from hearth.text.links import clean_url
from hearth.text.urls import normalize_url


def letters() -> None:
    raw, at, bad, newer = rustlib.call("letters", b""), 0, [], 0
    word, space, digit = re.compile(r"\w"), re.compile(r"\s"), re.compile(r"\d")
    for code in (c for c in range(0x110000) if not 0xD800 <= c < 0xE000):
        bits = struct.unpack_from("<I", raw, at)[0]
        at += 4
        words = []
        for _ in range(3):
            end = raw.index(b"\0", at) if code else at + (raw[at] == 0)
            words.append(raw[at:end].decode())
            at = end + 1 if code else at + 2
        c = chr(code)
        if not code:
            continue
        kinds = (
            c.isspace(),
            c.isalpha(),
            c.isalnum(),
            c.isdecimal(),
            c.isdigit(),
            c.isupper(),
            c.islower(),
            c.isprintable(),
            bool(word.match(c)),
            bool(space.match(c)),
            bool(digit.match(c)),
            unicodedata.category(c) == "Cn" and code >= 0x378,
            bool(word.match(c)),
        )
        want = sum(b << i for i, b in enumerate(kinds)) | (int(c) + 1 if c.isdecimal() else 0) << 16
        if unicodedata.category(c) == "Cn":  # `py::unknown`: Python reads such a page
            newer += bits != want
        elif bits != want or words != [c.casefold(), c.lower(), c.upper()]:
            bad.append((hex(code), f"{bits ^ want:b}", words))
    print(
        "characters that differ:",
        len(bad),
        bad[:12],
        "| unknown to this Python and different here:",
        newer,
    )


MARKS = [
    *ODD,
    "Σ",
    "ΑΣ",
    "ß",
    "ŉ",
    "ﬁ",
    "\u1100\u1161\u11a8",
    "각",
    "e\u0301",
    "\u0323\u0307",
    "s\u0323\u0307",
    "\u0344",
    "①",
    "℡",
    "㍿",
    "ｶﾞ",
    "&amp;",
    "&#8217;",
    "&#x80;",
    "&#xD800;",
    "&notit;",
    "&copy",
    "&#0;",
    "&nbsp",
    "&bogus;",
    "&;",
    "&#;",
    "&#x;",
    "\x0b",
    "\x0c",
    "\u2029",
    "word",
    "two words",
    "ab",
]
PIECES = [
    "http",
    "https",
    "HTTP",
    "mailto",
    ":",
    "//",
    "/",
    "?",
    "#",
    "&",
    "=",
    ";",
    "@",
    "..",
    ".",
    "a.example",
    "WWW.B.example:8080",
    ":80",
    ":443",
    ":x",
    "user",
    "%20",
    "%E9",
    "%D0%96",
    "%zz",
    "utm_source=1",
    "fbclid=2",
    "q=a+b",
    "é",
    " ",
    "\t",
    "\n",
    "path",
    "x",
    "//x",
    "[::1]",
    "℀",
    "a:b",
    "//",
    "/./",
    "/../",
    "*",
    "tel:1",
]
JSONS = [
    "{",
    "}",
    "[",
    "]",
    ",",
    ":",
    '"a"',
    '"b\\u00e9"',
    '"\\ud83d\\ude00"',
    '"x\ny"',
    "1",
    "-0",
    "1.50",
    "1e400",
    "-2E-3",
    "01",
    "12345678901234567890",
    "true",
    "false",
    "null",
    "NaN",
    "-Infinity",
    " ",
    '"\\q"',
    "'a'",
    '"@type"',
]


def random_json(r: random.Random, depth: int = 0) -> Any:
    kind = r.randrange(9 if depth < 4 else 7)
    if kind == 7:
        return [random_json(r, depth + 1) for _ in range(r.randrange(4))]
    if kind == 8:
        return {
            r.choice(["a", "b", "é", "@id", ""]): random_json(r, depth + 1)
            for _ in range(r.randrange(5))
        }
    return [
        None,
        True,
        r.randrange(-(10**20), 10**20),
        r.randrange(100),
        r.uniform(-1e6, 1e6),
        "".join(r.choices(MARKS, k=3)),
        r.choice([1e16, 1e-5, 0.0, -0.0, 1e300]),
    ][kind]


def raising(function: Callable[..., Any], *args: Any) -> Any:
    try:
        return function(*args)
    except ValueError as why:
        return why


def address(url: str) -> Any:
    parts = urlsplit(url)
    return (
        *parts,
        parts.hostname,
        parts.username,
        raising(lambda: parts.port)
        if not isinstance(raising(lambda: parts.port), ValueError)
        else "bad",
    )


Case = tuple[str, tuple[Any, ...], Any]


def numbers_and_times(r: random.Random, a: int, b: int) -> list[Case]:
    day = datetime.date.fromordinal(r.randrange(1, 3652059))
    zone = r.choice(
        [None, datetime.UTC, datetime.timezone(datetime.timedelta(minutes=r.randrange(-700, 800)))]
    )
    when = datetime.datetime(
        r.randrange(2, 9998),
        day.month,
        1,
        r.randrange(24),
        r.randrange(60),
        r.randrange(60),
        r.choice([0, 0, 123456, 5]),
        zone,
    )
    x = r.choice(
        [
            r.uniform(-1e5, 1e5),
            r.random() * 10 ** r.randrange(-12, 25),
            float(r.randrange(2000)),
            round(r.uniform(0, 100), 2),
        ]
    )
    return [
        ("float", (x,), str(x)),
        ("thousands", (b * 10**a,), f"{b * 10**a:,}"),
        (
            "day",
            (day, a * b),
            raising(lambda: (day + datetime.timedelta(days=a * b), day.weekday(), day.toordinal())),
        ),
        (
            "time",
            (when,),
            (when.astimezone(datetime.UTC).isoformat() if zone else when.isoformat()),
        ),
    ]


def cases(r: random.Random) -> list[Case]:
    text = "".join(r.choices(MARKS, k=r.randrange(9)))
    a, b = r.randrange(6), r.randrange(12)
    url, base = (
        "".join(r.choices(PIECES, k=r.randrange(9))),
        r.choice(
            ["", "https://a.example/b/c;d?e=f#g", "http://a.example", "mailto:x@y", "//n.example/x"]
        ),
    )
    if r.random() < 0.6:
        url = r.choice(["https://a.example", "http://B.example:80/", "//c.example", ""]) + url
    source = (
        json.dumps(random_json(r), ensure_ascii=r.random() < 0.5)
        if r.random() < 0.6
        else "".join(r.choices(JSONS, k=r.randrange(8)))
    )
    whole = r.choice(["", "0", "00", "7", "1234"])
    last = r.randrange(10)
    money = f"{whole}{last}{r.choice(['', '.0', '.50', '.0000001', '.00', '.125', '.0000000'])}"
    return [
        *numbers_and_times(r, a, b),
        ("split", (text,), text.split()),
        ("lines", (text,), text.splitlines()),
        ("strip", (text,), text.strip()),
        ("fold", (text,), text.casefold()),
        ("lower", (text,), text.lower()),
        ("upper", (text,), text.upper()),
        ("cut", (text, a, b), text[a:b]),
        ("tail", (text, a), text[-a:] if a else ""),
        ("units", (text,), content_units(text)),
        ("nfkc", (text,), unicodedata.normalize("NFKC", text)),
        ("unescape", (text,), html.unescape(text)),
        ("decimal", (money,), str(Decimal(money))),
        ("equal", (money, "7.50"), Decimal(money) == Decimal("7.50")),
        ("urlsplit", (url,), raising(address, url)),
        ("urljoin", (base, url), raising(urljoin, base, url)),
        ("clean_url", (url, base), clean_url(url, base)),
        ("normalize_url", (url,), raising(normalize_url, url)),
        ("unquote", (url,), unquote(url)),
        ("parse_qsl", (url,), parse_qsl(url, keep_blank_values=True)),
        ("loads", (source,), raising(lambda: json.loads(source, strict=False))),
    ]


def basics(count: int) -> None:
    page, r, names = record.Page(), random.Random(1222), set()  # noqa: S311
    for _ in range(count):
        for name, given, answer in cases(r):
            if not any(
                isinstance(x, str)
                and not x.isascii()
                and any(unicodedata.category(c) == "Cn" for c in x)
                for x in given
            ):
                names.add(name)
                back = (
                    struct.pack("<BI", 14, page.string("ValueError"))
                    if isinstance(answer, ValueError)
                    else page.value(answer)
                )
                page.cases.append(page.record(name, dict(zip("abc", given, strict=False))) + back)
    reply = rustlib.call(
        "check",
        f"basics 1 1 {','.join(sorted(names))}\n".encode() + struct.pack("<I", 0) + page.bytes(),
    ).decode()
    shown: dict[str, int] = {}
    for row in reply.split("\n"):
        kind, name, *rest = row.split("\t")
        if kind == "sum":
            print(
                f"  {name:14} identical {rest[0]:>6}  left to Python {rest[2]:>5}  "
                f"different {rest[3]:>4}  missing {rest[4]}"
            )
        elif rest[1] in {"different", "fault"} and shown.setdefault(name, 0) < 3:
            shown[name] += 1
            print("   ", name, rest)


if __name__ == "__main__":
    letters()
    basics(int(sys.argv[1]) if len(sys.argv) > 1 else 5_000)
