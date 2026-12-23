"""Words, sentences, stories, tables, code and formulas of the made-up pages (made_up.py)."""

from __future__ import annotations

import random

WORDS = [
    "alder",
    "basin",
    "cobalt",
    "drift",
    "ember",
    "fathom",
    "gravel",
    "harbor",
    "inlet",
    "juniper",
    "kettle",
    "lantern",
    "meadow",
    "nickel",
    "orchard",
    "pebble",
    "quarry",
    "ripple",
    "saddle",
    "timber",
    "upland",
    "valley",
    "willow",
    "yarrow",
    "zenith",
    "amber",
    "bridge",
    "copper",
    "dune",
    "estuary",
    "falcon",
    "glacier",
    "hollow",
    "island",
    "jetty",
    "knoll",
    "ledger",
    "marble",
    "north",
    "oak",
    "pine",
    "quill",
    "river",
    "stone",
    "tunnel",
    "urban",
    "violet",
    "winter",
    "young",
    "zephyr",
    "the",
    "of",
    "and",
    "to",
    "in",
    "is",
    "for",
    "with",
    "on",
    "that",
    "was",
    "by",
    "from",
]
OTHER = [
    "déjà",
    "Łódź",
    "Straße",
    "жовтень",
    "річка",
    "データ",
    "東京",
    "서울",
    "हिन्दी",
    "\uff41\uff42",
    "naïve",
    "ﬁn",
    "İzmir",
    "m²",
    "x\u200dy",
    "—",
    "…",
    "№",
    "½",
]
MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


class Prose:
    def __init__(self, seed: int) -> None:
        self.r = random.Random(seed)  # noqa: S311 - the same pages every time

    def words(self, low: int, high: int) -> str:
        r = self.r
        return " ".join(
            r.choice(OTHER) if r.random() < 0.03 else r.choice(WORDS)
            for _ in range(r.randint(low, high))
        )

    def sentence(self) -> str:
        r, text = self.r, self.words(6, 24).capitalize()
        if r.random() < 0.2:
            text = text.replace(" ", f' <a href="/{self.slug()}">{self.words(1, 5)}</a> ', 1)
        if r.random() < 0.15:
            text += r.choice(
                [
                    " [1]",
                    "<sup>2</sup>",
                    f" ({self.date()})",
                    " **bold** _x_",
                    " `code`",
                    " H<sub>2</sub>O",
                    " 3 < 4 & 5 > 2",
                    " $5.00",
                ]
            )
        return text + r.choice([".", ".", ".", "?", "!", "…", ":"])

    def paragraph(self, low: int = 1, high: int = 5) -> str:
        return " ".join(self.sentence() for _ in range(self.r.randint(low, high)))

    def slug(self) -> str:
        return "-".join(self.r.choice(WORDS) for _ in range(self.r.randint(1, 4)))

    def date(self) -> str:
        r = self.r
        year, month, day = r.randint(2019, 2027), r.randint(1, 12), r.randint(1, 28)
        name = MONTHS[month - 1]
        return r.choice(
            [
                f"{name} {day}, {year}",
                f"{day} {name[:3]} {year}",
                f"{year}-{month:02}-{day:02}",
                f"{month}/{day}/{year}",
                f"{year}-{month:02}-{day:02}T{r.randint(0, 23):02}:05:00+02:00",
                f"{name} {year}",
                "3 days ago",
                f"{name[:3]}. {day}",
            ]
        )

    def price(self) -> str:
        r = self.r
        n = f"{r.randint(1, 1999):,}.{r.randint(0, 99):02}"
        return r.choice(
            [
                f"${n}",
                f"{n} €",
                f"£{n}",
                f"USD {n}",
                f"{r.randint(5, 900)} грн",
                f"R$ {n}",
                f"{n} zł",
            ]
        )

    def some(self, make: object, low: int, high: int) -> str:
        return "".join(make() for _ in range(self.r.randint(low, high)))  # type: ignore[operator]

    # pieces
    def story(self) -> str:
        r = self.r
        head = (
            f'<h1>{self.words(4, 10).title()}</h1><p class="byline">By <a rel=author href="/a">'
            f"{self.words(2, 2).title()}</a></p>"
        )
        when = r.choice(
            [
                (
                    f'<time datetime="2026-0{r.randint(1, 9)}-1{r.randint(0, 9)}T09:30:00Z">'
                    f"{self.date()}</time>"
                ),
                f"<p>Published {self.date()} | Updated {self.date()}</p>",
                f"<span>{self.date()}</span>",
            ]
        )
        body = self.some(
            lambda: r.choice(
                [
                    f"<p>{self.paragraph()}</p>",
                    f"<h2>{self.words(2, 6)}</h2>",
                    f"<blockquote><p>{self.paragraph()}</p></blockquote>",
                    self.figure(),
                    self.gallery(),
                    self.listing(),
                    f"<aside><h3>Related</h3>{self.cards()}</aside>",
                ]
            ),
            3,
            14,
        )
        tail = r.choice(
            [
                "",
                f"<p>Subscribe to continue reading {self.words(3, 6)}</p>",
                '<div class="share-links"><a href="/s">Share</a> <a href="/t">Tweet</a></div>',
                f"<h2>More stories</h2>{self.cards()}",
                f"<p>Follow {self.words(1, 2)} on <a href='/x'>X</a></p>",
            ]
        )
        return (
            f'<article class="{r.choice(["post", "entry-content", "article-body"])}">'
            f"{head}{when}{body}{tail}</article>"
        )

    def figure(self) -> str:
        alt = self.words(3, 9)
        return (
            f'<figure><img src="/{self.slug()}.jpg" width=640 height=400 alt="{alt}">'
            f"<figcaption>{self.r.choice([alt, self.words(3, 9)])}</figcaption></figure>"
        )

    def gallery(self) -> str:
        alt = self.words(6, 12)
        return (
            f'<div class="photo gallery"><div class="slide"><img src="/{self.slug()}.jpg" '
            f'alt="{alt}"><div class="caption-full"><p>{alt}</p></div>'
            f'<div class="caption-truncated">{" ".join(alt.split()[:4])}... <span '
            f'class="more-caption">More</span></div>'
            f'<div class="credit">{" ".join(alt.split()[-2:])}</div></div></div>'
        )

    def cards(self) -> str:
        return (
            "<ul>"
            + self.some(
                lambda: (
                    f'<li class="card-{self.r.randint(1, 9)}"><h3><a href="/{self.slug()}">'
                    f"{self.words(5, 11)}</a></h3><p>{self.words(0, 14)}</p></li>"
                ),
                3,
                9,
            )
            + "</ul>"
        )

    def listing(self) -> str:
        tag, r = self.r.choice(["ul", "ol", "ol start=4", "ol reversed", "ol type=a"]), self.r

        def item() -> str:
            start, text = r.choice(["", " value=7"]), self.words(1, 12)
            inner = [f"<ul><li>{self.words(1, 4)}</ul>", f"<p>{self.paragraph(1, 2)}</p>"]
            return f"<li{start}>{text}{r.choice(['', *inner])}</li>"

        items = self.some(item, 1, 8)
        return f"<{tag}>{items}</{tag.split()[0]}>"

    def cell(self, tag: str) -> str:
        r = self.r
        span = r.choice(["", "", "", " colspan=2", " rowspan=2", " align=right"])
        held = [self.words(0, 4), self.price(), self.date(), "1,234", "<b>x|y</b>", "<br>", "-"]
        return (
            f"<{tag}{span}>{r.choice([*held, '<ul><li>a<li>b</ul>'])}</{tag.split(maxsplit=1)[0]}>"
        )

    def table(self) -> str:
        r, cell = self.r, self.cell
        width = r.randint(1, 6)
        rows = self.some(
            lambda: "<tr>" + "".join(cell("td") for _ in range(width)) + "</tr>", 1, 12
        )
        head = r.choice(["", "<caption>" + self.words(2, 5) + "</caption>"]) + r.choice(
            ["", "<thead><tr>" + "".join(cell("th") for _ in range(width)) + "</tr></thead>"]
        )
        if r.random() < 0.3:
            rows = (
                f"<tr>{'<th scope=col>' + self.words(1, 2)}{'<th>' + self.words(1, 2)}</tr>"
                * r.randint(0, 1)
                + self.some(
                    lambda: (
                        f"<tr><th scope=row>{self.words(1, 3)}</th>"
                        f"{cell(r.choice(['td', 'th scope=row']))}</tr>"
                    ),
                    1,
                    5,
                )
            )
        return (
            f"<table{r.choice(['', ' class=infobox', ' role=presentation'])}>{head}<tbody>"
            f"{rows}</tbody></table>"
        )

    def code(self) -> str:
        r = self.r
        body = "\n".join(
            "    " * r.randint(0, 2)
            + r.choice(
                [
                    "def f(x):",
                    "return x + 1",
                    "# note",
                    "let a = [1, 2];",
                    "$ make all",
                    "&lt;div&gt;",
                    "+ added",
                    "- gone",
                    "```",
                    '{"a": 1}',
                ]
            )
            for _ in range(r.randint(1, 12))
        )
        return r.choice(
            [
                f'<pre><code class="language-python">{body}</code></pre>',
                f'<div class="highlight"><pre>{body}</pre></div>',
                f"<p>Use <code>{self.slug()}</code> here.</p>",
                (
                    f'<table class="highlight"><tr><td class="gutter">1<br>2</td><td '
                    f'class="code"><pre>{body}</pre></td></tr></table>'
                ),
                f"<textarea class=code-editor>{body}</textarea>",
                "<pre>"
                + "".join(f"<div class='line'>{line}</div>" for line in body.split("\n"))
                + "</pre>",
            ]
        )

    def maths(self) -> str:
        a, b, n = self.r.choice("abcxyz"), self.r.choice("\u03b1βπkn"), self.r.randint(2, 9)
        return self.r.choice(
            [
                (
                    f"<math><mfrac><mi>{a}</mi><msup><mi>{b}</mi><mn>{n}</mn></msup></mfrac><mo>"
                    f"=</mo><msqrt><mn>{n}</mn></msqrt></math>"
                ),
                (
                    f'<math display="block"><semantics><mrow><mi>{a}</mi></mrow><annotation '
                    f'encoding="application/x-tex">{a}^{{{n}}} + \\frac{{1}}{{{n}}}</annotation>'
                    f"</semantics></math>"
                ),
                (
                    f"<p>where {a}<sub>{n}</sub> &times; 10<sup>-{n}</sup> and the {n}<sup>th</sup>"
                    f" term \\({a}^2\\) or $${a}+{n}$$.</p>"
                ),
                (
                    f"<math><munderover><mo>&sum;</mo><mrow><mi>i</mi><mo>=</mo><mn>1</mn></mrow>"
                    f"<mi>{a}</mi></munderover><mtable><mtr><mtd><mn>1</mn></mtd><mtd><mn>{n}</mn>"
                    f"</mtd></mtr></mtable></math>"
                ),
            ]
        )
