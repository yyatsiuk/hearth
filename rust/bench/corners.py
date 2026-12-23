"""Corner cases as pages: the shapes the made-up pages miss, and the pages that hearth's own unit
tests write out.

The unit tests are read as text (no test runs here): every piece of markup in them becomes a page,
at the address that stands in the same test. Their words are invented too, so a difference may be
shown in full. `record.py corners` puts them into the set `tests`.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import made_up

TESTS = Path(__file__).resolve().parents[2] / "tests/unit"
MARKUP = re.compile(r"<(?:[a-z][a-z0-9]*)(?:\s[^<>]*)?>", re.I)
SHORTEST = 30
Page = tuple[str, str, bytes, dict[str, str]]


def _text(node: ast.AST) -> str:
    """A constant, or an f-string with 7 in place of each value."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else ""
    if isinstance(node, ast.JoinedStr):
        return "".join(
            _text(part) if isinstance(part, ast.Constant) else "7" for part in node.values
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _text(node.left) + _text(node.right)
    return ""


def _strings(scope: ast.AST) -> list[str]:
    found: list[str] = []
    pending = [scope]
    while pending:
        node = pending.pop()
        if text := _text(node):
            found.append(text)
        else:
            pending.extend(reversed(list(ast.iter_child_nodes(node))))
    return found


def _address(strings: list[str]) -> str:
    return next((s for s in strings if re.fullmatch(r"https?://[^\s<>\"']+", s)), "")


def _whole(markup: str) -> str:
    return (
        markup
        if re.search(r"<(?:html|body|!doctype)", markup, re.I)
        else f"<html><head><title>Alder basin</title></head><body>{markup}</body></html>"
    )


def from_tests() -> Iterator[Page]:
    seen: set[str] = set()
    for file in sorted(TESTS.rglob("test_*.py")):
        module = ast.parse(file.read_text())
        everywhere = _address(_strings(module)) or "https://site.example/page"
        number = 0
        for part in module.body:
            strings = _strings(part)
            for text in strings:
                if len(text) < SHORTEST or not MARKUP.search(text) or text in seen:
                    continue
                seen.add(text)
                number += 1
                yield (
                    f"unit-{file.stem.removeprefix('test_')}-{number:03}",
                    _address(strings) or everywhere,
                    _whole(text).encode("utf-8", "ignore"),
                    {"content-type": "text/html; charset=utf-8"},
                )


class Corner(made_up.Maker):
    """Each method makes a whole body around one rule; `title` is the page's title."""

    title = "Alder basin"
    head = ""

    def named_heading(self) -> str:
        name = self.words(2, 3)[:28].strip()
        self.title = f"{name.title()} | Willow"
        self.head = '<meta property="og:type" content="article">'
        return (
            f"<h1>{self.words(1, 2)}</h1><p>{self.paragraph()}</p><h1>{name}</h1><p>"
            f"{self.paragraph()}</p>{self.cards()}<h1>{self.words(5, 9)}</h1><p>"
            f"{self.paragraph()}</p>{self.cards()}"
        )

    def row_headings(self) -> str:
        r = self.r
        rows = [
            f"<tr><th scope=row>{self.words(1, 3)}</th></tr>",
            (
                f"<tr><th scope=row>{self.words(1, 2)}</th><th scope=row>{self.words(1, 2)}</th>"
                f"</tr>"
            ),
            f"<tr><th scope=col>{self.words(1, 2)}</th><th>{self.words(1, 2)}</th></tr>",
            (f"<tr><td role=columnheader>{self.words(1, 2)}</td><th>{self.words(1, 1)}</th></tr>"),
            *(
                f"<tr><th scope=row>{self.words(1, 2)}</th><td>{self.price()}</td></tr>"
                for _ in range(4)
            ),
            f"<tr><td>{self.words(1, 2)}</td><td>{self.date()}</td></tr>",
        ]
        r.shuffle(rows)
        return (
            f"<p>{self.paragraph()}</p><table>{''.join(rows)}</table><table "
            f"aria-rowcount={r.randint(1, 40)}><tr><th scope=row>{self.words(1, 1)}</th></tr>"
            f"</table>"
        )

    def empty_panels(self) -> str:
        names = [
            "Reviews (0)",
            "0 comments",
            "Reviews (12)",
            "No results",
            "Comments",
            "Details (0, 3)",
            "Zero answers",
            "Specifications",
            self.words(12, 20),
        ]
        self.r.shuffle(names)
        tabs = "".join(
            (
                f"<button role=tab aria-controls=p{i} "
                f"aria-selected={'true' if i == 0 else 'false'}>{n}</button>"
            )
            for i, n in enumerate(names[:4])
        )
        panels = "".join(
            (
                f"<div role=tabpanel id=p{i} {'' if i == 0 else 'hidden'}>"
                f"{self.paragraph() if i == 0 else ''}</div>"
            )
            for i in range(4)
        )
        folds = "".join(
            (
                f"<h3><button aria-expanded=false aria-controls=q{i}>{n}</button></h3><div "
                f"id=q{i} hidden></div>"
            )
            for i, n in enumerate(names[4:])
        )
        gone = "".join(
            f"<button aria-expanded=false aria-controls=nowhere{i}>{n}</button>"
            for i, n in enumerate(names[:3])
        )
        return (
            f"<main><h1>{self.words(3, 6)}</h1><p>{self.paragraph()}</p><div role=tablist>"
            f"{tabs}</div>{panels}{folds}{gone}<details><summary>{names[5]}</summary></details>"
            f"</main>"
        )

    def long_amounts(self) -> str:
        lines = [f"{self.words(4, 7)} {self.price()} {self.words(1, 3)}" for _ in range(5)] + [
            f"{self.price()} {self.price()}",
            f"from {self.price()}",
        ]
        card = "".join(
            (
                f'<li class=product-card><a href="/p/{self.slug()}"><img src=/i.jpg alt=x>'
                f"{self.words(3, 6)}</a><span class=price>{line}</span></li>"
            )
            for line in lines
        )
        # its price stands in the text only
        offer = (
            '<script type="application/ld+json">{"@context":"https://schema.org",'
            '"@type":"Product","name":"Alder kettle"}</script>'
        )
        one = f"{self.words(5, 7)} {self.price()} {self.words(2, 4)}"
        return (
            f"{offer}<div><h1>Alder kettle</h1><p>{one}</p><button>Add to cart</button></div>"
            f"<p>{self.paragraph()}</p>{'' if self.r.random() < 0.5 else f'<ul>{card}</ul>'}"
        )

    def odd_links(self) -> str:
        """Addresses that look like a tracking key and are none, among real ones."""
        keys = [
            "utm_source=a",
            "utm_=b",
            "utmost=c",
            "utm=d",
            "UTM_medium=e",
            "gclid=f",
            "gclid2=g",
            "fbclid=h",
            "xfbclid=i",
            "mc_cid=j",
            "mc_eid=k",
            "mc_id=l",
            "q=utm_x",
            "%75tm_term=m",
        ]
        self.r.shuffle(keys)
        links = "".join(
            (
                f"<li><a "
                f'href="/{self.slug()}?{"&".join(keys[i : i + 1 + i % 3])}'
                f'{"#part" if i % 4 == 0 else ""}">'
                f"{self.words(2, 4)}</a></li>"
            )
            for i in range(len(keys))
        )
        return f"<h1>{self.words(3, 6)}</h1><p>{self.paragraph()}</p><ul>{links}</ul>"

    def numbered_gutters(self) -> str:
        """Gutters that no class names: only their numbers give them away."""
        body = "\n".join(self.words(1, 4) for _ in range(2))
        items = "".join(f"<li>{i}</li>" for i in range(1, 4))
        table = f"<table><tr><td>1\n2</td><td><pre>{body}</pre></td></tr></table>"
        rows = "".join(
            f"<tr><td>{i}</td><td class=code>{self.words(1, 4)}</td></tr>" for i in (1, 2)
        )
        return (
            f"<p>{self.paragraph()}</p>{table}<table>{rows}</table><div class=highlight><ul>"
            f"{items}</ul><pre>{body}</pre></div><pre><ol>{items}</ol><code>{body}</code></pre>"
        )

    def quoted_code(self) -> str:
        """Code and unfilled fields in quotes inside quotes, with fences and quote marks of their
        own (markdown._FENCE)."""
        r = self.r
        lines = ["```", "> ```", ">  > ~~~~", "~~~", "", "", "  >", "\t> ````", "{{ field }}"]
        code = "\n".join(r.choice([*lines, self.words(1, 4)]) for _ in range(r.randint(3, 14)))
        depth = r.choice([1, 2, 3, 24, 40, 90])
        inner = f"<p>{self.sentence()}</p><pre>{code}</pre><p>{{{{ name }}}}</p>"
        inner += f"<p>{r.choice(lines)}</p>"
        quoted = "<blockquote>" * depth + inner + "</blockquote>" * depth
        return f"<p>{self.paragraph()}</p>{quoted}<p>{{{{ total }}}} {self.sentence()}</p>"


# A new kind goes to the end: the pages before it stay the same.
CORNERS = (
    "named_heading",
    "row_headings",
    "empty_panels",
    "long_amounts",
    "odd_links",
    "numbered_gutters",
    "quoted_code",
)
# Two or more `widget-*` link boxes beside an older template's headline (article_chrome._prune).
WIDGETS = (
    "<!doctype html><html lang=en><head><title>Amber Kettle Meadow Report</title><meta "
    'property="og:title" content="Amber Kettle Meadow Report"></head>'
    "<body><div class=sheet><h1>Amber Kettle Meadow Report</h1><p>"
    + "Alder basin cobalt drift ember fathom gravel harbor inlet juniper kettle lantern. "
    * 3
    + "</p></div>"
    '<aside class=rail><div class="widget-1"><a href="/a">alder basin</a> <a href="/b">'
    'cobalt drift</a> <a href="/c">ember fathom</a></div>'
    '<div class="widget_recent"><a href="/d">gravel harbor</a> <a href="/e">inlet '
    'juniper</a> <a href="/f">kettle lantern</a></div></aside></body></html>'
)
# A code block whose text holds backticks and whose language holds a character a fence drops
# (markdown.fence).
FENCE = (
    "<!doctype html><html lang=en><head><title>Alder basin</title></head><body><pre><code "
    'class="language-c#">one ``` two</code></pre></body></html>'
)
EACH = 20


def made() -> Iterator[Page]:
    for number in range(EACH * len(CORNERS)):
        kind = CORNERS[number // EACH]
        corner = Corner(90_000 + number)
        body = getattr(corner, kind)()
        text = (
            f"<!doctype html><html lang=en><head><title>{corner.title}</title>"
            f"{corner.head}</head><body>{body}</body></html>"
        )
        yield (
            f"corner-{kind}-{number:03}",
            f"https://site.example/{corner.slug()}",
            text.encode(),
            {"content-type": "text/html; charset=utf-8"},
        )
    yield (
        "corner-widgets",
        "https://site.example/news/amber",
        WIDGETS.encode(),
        {"content-type": "text/html; charset=utf-8"},
    )
    yield (
        "corner-fence",
        "https://site.example/docs/fence",
        FENCE.encode(),
        {"content-type": "text/html; charset=utf-8"},
    )


def pages() -> Iterator[Page]:
    yield from made()
    yield from from_tests()
