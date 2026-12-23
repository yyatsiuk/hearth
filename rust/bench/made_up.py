"""Made-up pages: invented words in the shapes hearth reads, with awkward markup dropped in.
Nothing here comes from a real page, so the bench may show their text in full. `pages(n)` gives
the same pages every time.

Each kind of page aims at one or two parcels. To aim at a rule the recorded pages never reach, add
a piece to `KINDS`.
"""

from __future__ import annotations

import dataclasses
import random
from collections.abc import Iterator

from made_up_prose import Prose

from hearth.engine.snapshot.page import Node, PageSnapshot, Rect

SNIPS = [
    "<aside>",
    "</aside>",
    "<nav>",
    "</div>",
    "</ul>",
    "<main>",
    "<article>",
    "<div role=main>",
    '<div class="with-sidebar my_cookie-bar">',
    "<div class=share-links id=x_related>",
    '<base href="//x.example/a/b;c?d">',
    '<base href="/q/r/">',
    '<a href="  ../x?utm_source=1&b=2&%75tm_x=3#f">k</a>',
    '<a href="HTTP://U:P@H.example/">k</a>',
    '<a href="//CASE.example?q">k</a>',
    '<a href="http:rel/./a/../b//c;p">k</a>',
    '<a href="mailto:A@b.example">m</a>',
    '<a href="?x=1;2">k</a>',
    '<a href="a;b/c;d">k</a>',
    '<a href="java\tscript:x">k</a>',
    '<a href="http://:80/">k</a>',
    '<a href="/%zz/%e9?a=%zz&fbclid=1">k</a>',
    '<a href="..">k</a>',
    '<a href="#">k</a>',
    "<div hidden>",
    "<div hidden=UNTIL-found>",
    '<div style="DISPLAY : none ; color:red">',
    '<div style="position:fixed; opacity :0!important">x',
    '<div style="x;display:;visibility:  ;a b:c">',
    '<p style="display:block">',
    (
        "<style>.a{display:none}@media screen and (min-width:600px) and (max-width : "
        "1300px){.b,.c > .d{display:none!important;}}/*.p{display:none}*/.x .c{display : "
        "block}</style>"
    ),
    (
        "<style>@media print{.a{display:none}}@media (width>=1280px){.e[x]{color:red;"
        "display:none}}@container z (width<9px){.f{display:none}}</style>"
    ),
    '<p class="a">',
    '<p class="b d-md-none">',
    '<p class="d-none d-xl-block">',
    '<p class="e f">',
    "<p class=printfooter>",
    "<dialog>",
    "<dialog open>",
    "<input type=HIDDEN>",
    "<details>",
    "<table role=none>",
    '<svg viewBox="0,0 300 200"><title>t</title></svg>',
    '<img width=300 height="200px ">',
    "<img width=1.5 height=2.>",
    "\x0b",
    "\x1f",
    "\x7f",
    "\x85",
    "&#1;",
    "&#x85;",
    "&nbsp;",
    "\u2028",
    "\u2060",
    "\ufffe",
    "\U0001f600",
    " \u0149 \u0130 \u1e9e \u017f \u212a \u03a3\u03a3 ",
    "\u0660\u0661",
    "\u4e2d\u6587\u5b57",
    "\ud55c\uae00",
    "\u0915\u0930\u0947\u0902",
    "<blockquote class=quote>",
    "<h2>t</h2>",
    (
        '<ul><li class="card-1">one two three four five six seven eight nine<li class="card-2">'
        "one two three four five six seven eight nine<li class=card-3>one two three four five "
        "six seven eight nine</ul>"
    ),
    "<div>Alpha beta gamma delta epsilon zeta eta theta iota</div>",
    "<p>Alpha beta gamma delta epsilon zeta eta theta iota</p>",
    "<p>\xc4lpha <b>beta</b> gamma delta epsilon zeta eta theta iota</p>",
    "<!-- c -->",
    "<![CDATA[x]]>",
    "<?pi x?>",
    '<x:y z:w=1 @a="b">',
    "<p a\"b=1 c'd=2>",
]

OPEN = ["9:00 AM - 5:00 PM", "Closed", "10\u201318", "Open 24 hours"]


class Maker(Prose):
    """The kinds of page that carry data or controls."""

    def product(self) -> str:
        r, name, price = self.r, self.words(2, 5).title(), self.price()
        n = r.randint(1, 900)
        data = (
            f'<script type="application/ld+json">{{"@context":"https://schema.org",'
            f'"@type":"Product","name":"{name}","sku":"{n}77","offers":{{"@type":"Offer",'
            f'"price":"{n}.50","priceCurrency":"USD",'
            f'"availability":"https://schema.org/{r.choice(["InStock", "OutOfStock"])}"}},'
            f'"aggregateRating":{{"ratingValue":4.{r.randint(0, 9)},'
            f'"reviewCount":{n}}}}}</script>'
        )
        size = "".join(
            (
                f"<label><input type=radio name=size {r.choice(['', 'checked', 'disabled'])}>"
                f"{s}</label>"
            )
            for s in ("S", "M", "L")
        )
        pick = "".join(
            f"<option {r.choice(['', 'selected'])}>{self.words(1, 2)}</option>" for _ in range(3)
        )
        grid = "".join(
            (
                f'<div class="product-card"><a href="/p/{self.slug()}"><img src=/i.jpg '
                f'alt="{self.words(2, 4)}">{self.words(3, 6)}</a><span class=price>'
                f"{self.price()}</span></div>"
            )
            for _ in range(r.randint(0, 12))
        )
        return (
            f'{data}<div itemscope itemtype="https://schema.org/Product"><h1 itemprop=name>'
            f'{name}</h1><span class="price">{price}</span> <s>{self.price()}</s><fieldset>'
            f"<legend>Size</legend>{size}</fieldset>"
            f"<label>Colour <select>{pick}</select></label><button>Add to cart</button>"
            f"<p>{r.choice(['In stock', 'Only 3 left', 'Pick up today at'])} "
            f"{self.words(0, 3)}</p>"
            f"<details><summary>Details</summary><dl><dt>Width</dt><dd>{n} cm</dd><dt>"
            f"Made of</dt><dd>{self.words(1, 3)}</dd></dl></details></div><section><h2>"
            f"You may also like</h2>{grid}</section>"
        )

    def place(self) -> str:
        hours = "".join(
            (f"<tr><td>{day}</td><td>{self.r.choice(OPEN)}</td></tr>")
            for day in [
                "Monday",
                "Tuesday",
                "Wednesday",
                "Thursday",
                "Friday",
                "Saturday",
                "Sunday",
            ]
        )
        data = (
            '<script type="application/ld+json">{"@type":"Restaurant","name":"'
            + self.words(2, 3)
            + '","telephone":"+1 555 0100","address":{"streetAddress":"1 '
            + self.words(1, 2)
            + ' St","addressLocality":"Oakdale"},'
            '"openingHoursSpecification":[{"dayOfWeek":["Monday","Friday"],'
            '"opens":"09:00","closes":"17:00"}],"geo":{"latitude":1.5,'
            '"longitude":-2.25}}</script>'
        )
        return (
            f"{data}<h1>{self.words(2, 4)}</h1><p>4.{self.r.randint(0, 9)} stars (1,204 "
            f"reviews)</p><h2>Hours</h2><table>{hours}</table><p>Call (555) 010-0123</p><p>"
            f"{self.paragraph()}</p>"
        )

    def posting(self) -> str:
        data = (
            '<script type="application/ld+json">{"@type":"JobPosting","title":"'
            + self.words(2, 4)
            + '","datePosted":"2026-1'
            + str(self.r.randint(0, 2))
            + '-03","validThrough":"2027-01-01","employmentType":"FULL_TIME",'
            '"hiringOrganization":{"name":"'
            + self.words(1, 2)
            + (
                '"},"baseSalary":{"currency":"USD","value":{"minValue":100000,'
                '"maxValue":150000,"unitText":"YEAR"}},"description":"&lt;p&gt;'
            )
            + self.words(20, 60)
            + '&lt;/p&gt;"}</script>'
        )
        return (
            f"{data}<h1>{self.words(2, 4)}</h1><p>Posted {self.date()} · Remote · $100,000 - "
            f"$150,000 a year</p>{self.listing()}<p>{self.paragraph()}</p><button>Apply "
            f"now</button>"
        )

    def forum(self) -> str:
        def post() -> str:
            return (
                f'<div class="post comment" id=c{self.r.randint(1, 99)}><span class=user>'
                f"{self.words(1, 1)}</span> <time>{self.date()}</time><blockquote class=quote>"
                f"{self.words(8, 20)}</blockquote><p>{self.paragraph()}</p><a href=#>Reply</a>"
                f"</div>"
            )

        return f"<h1>{self.words(3, 8)}</h1>{self.some(post, 2, 9)}"

    def tabs(self) -> str:
        r = self.r
        names = [self.words(1, 2) for _ in range(3)]
        buttons = "".join(
            (
                f"<button role=tab aria-controls=p{i} "
                f"aria-selected={'true' if i == 0 else 'false'}>{n}</button>"
            )
            for i, n in enumerate(names)
        )
        panels = "".join(
            (
                f"<div role=tabpanel id=p{i} {r.choice(['', 'hidden'])}>"
                f"{self.paragraph() if r.random() < 0.7 else ''}</div>"
            )
            for i in range(3)
        )
        more = (
            f"<button aria-expanded=false aria-controls=q1>{self.words(3, 6)}?</button><div "
            f"id=q1 hidden><p>{self.paragraph()}</p></div>"
        )
        return f"<div role=tablist>{buttons}</div>{panels}{more}"

    def wall(self) -> str:
        return self.r.choice(
            [
                (
                    "<h1>Checking your browser</h1><p>Please wait a few seconds. This process is "
                    "automatic.</p>"
                ),
                "<h1>403 Forbidden</h1><p>Access denied. Reference #18.</p>",
                "<h1>Page not found</h1><p>Error 404</p>",
                (
                    f"<form><label>Email<input type=email></label><input type=password><button>"
                    f"Sign in</button></form><p>{self.words(3, 8)}</p>"
                ),
                "<p>You need to enable JavaScript to run this app.</p><div id=root></div>",
                (f"<div class=paywall>Subscribe to read the full story. {self.words(5, 20)}</div>"),
                (
                    "<div id=onetrust-banner-sdk role=dialog>We use cookies <button>Accept "
                    "all</button><button>Reject</button></div>"
                ),
                f"<p>{self.words(1, 30)}</p><p>Loading...</p>",
                "<table role=grid><tr><th>Name<th>Total</table><p>No results found</p>",
            ]
        )


KINDS = (
    "story",
    "story",
    "listing",
    "table",
    "code",
    "maths",
    "product",
    "product",
    "place",
    "posting",
    "forum",
    "tabs",
    "wall",
    "cards",
)
PATHS = (
    "news/{}",
    "p/{}",
    "docs/{}",
    "blog/2026/11/{}",
    "jobs/{}",
    "",
    "search?q={}",
    "{}.html#part",
)


def _meta(m: Maker, title: str) -> str:
    r = m.r
    return "".join(
        r.sample(
            [
                '<meta property="og:type" content="article">',
                (
                    f'<meta property="article:published_time" '
                    f'content="2026-0{r.randint(1, 9)}-02T10:00:00Z">'
                ),
                '<base href="/q/">',
                f'<meta name=description content="{m.words(8, 20)}">',
                f'<link rel=canonical href="/{m.slug()}">',
                f'<meta name=author content="{m.words(2, 2)}">',
                (
                    f'<script type="application/ld+json">{{"@type":"NewsArticle",'
                    f'"headline":"{title}",'
                    f'"datePublished":"2026-1{r.randint(0, 2)}-09",'
                    f'"dateModified":"2026-12-0{r.randint(1, 9)}"}}</script>'
                ),
            ],
            r.randint(0, 5),
        )
    )


def _frame(m: Maker, main: str) -> str:
    """The page's own part between a header and a footer."""
    r = m.r
    nav = (
        (
            f"<header><nav><ul>"
            f"{m.some(lambda: f'<li><a href=/{m.slug()}>{m.words(1, 2)}</a>', 2, 12)}</ul>"
            f"</nav></header>"
        )
        if r.random() < 0.7
        else ""
    )
    foot = (
        f"<footer><p>© 2026 {m.words(1, 3)}</p>{m.cards() if r.random() < 0.3 else ''}</footer>"
        if r.random() < 0.7
        else ""
    )
    main = (
        f"<main>{main}</main>"
        if r.random() < 0.5
        else f"<div class={r.choice(['content', 'wrapper', 'page'])}>{main}</div>"
    )
    if r.random() < 0.2:
        main += main  # a phone's copy of the page
    return f"{nav}{main}{foot}"


def page(seed: int) -> tuple[str, str, bytes, dict[str, str]]:
    m = Maker(seed)
    r = m.r
    main = "".join(getattr(m, kind)() for kind in [r.choice(KINDS) for _ in range(r.randint(1, 4))])
    title = m.words(2, 8).title()
    meta = _meta(m, title)
    body = _frame(m, main)
    for _ in range(r.choice([0, 0, 1, 2, 5, 12])):
        at = body.find(">", r.randrange(len(body))) + 1
        body = body[:at] + r.choice(SNIPS) + body[at:]
    text = (
        f"<!doctype html><html lang={r.choice(['en', 'en-US', 'de', 'uk', 'fr', 'ja'])}><head>"
        f"<title>{title}</title>{meta}</head><body>{body}</body></html>"
    )
    url = (
        "https://"
        + r.choice(["site.example", "www.shop.example", "docs.example", "jobs.example"])
        + "/"
        + r.choice(PATHS).format(m.slug())
    )
    headers = {"content-type": "text/html; charset=utf-8"}
    if r.random() < 0.3:
        headers["last-modified"] = "Tue, 01 Dec 2026 08:00:00 GMT"
    return f"made-{seed:05}", url, text.encode("utf-8", "ignore"), headers


def pages(count: int, start: int = 0) -> Iterator[tuple[str, str, bytes, dict[str, str]]]:
    for seed in range(start, start + count):
        yield page(seed)


def drawn(snapshot: object, seed: int) -> object:
    """The same page as Chrome would report it: boxes, a few computed styles, some parts hidden or
    below the fold."""
    r = random.Random(seed)  # noqa: S311
    assert isinstance(snapshot, PageSnapshot)
    line = [0.0]

    def lay(node: Node, shown: bool, depth: int) -> Node:
        if node.tag in {"head", "script", "style", "template", "noscript"}:
            return node
        styles = dict(node.styles)
        roll = r.random()
        if depth > 3 and roll < 0.02:
            styles |= r.choice(
                [
                    {"display": "none"},
                    {"visibility": "hidden"},
                    {"opacity": "0"},
                    {"content-visibility": "auto"},
                ]
            )
        elif roll < 0.1:
            styles |= {"display": r.choice(["block", "flex", "grid", "inline-block"])}
        hides = "hidden" in node.attrs or styles.get("display") == "none"
        shown = shown and not hides
        top = line[0]
        children = tuple(lay(c, shown, depth + 1) for c in node.children)
        if node.tag == "#text":
            line[0] += 18.0 * (1 + len(node.text) // 90)
        size = (
            Rect(20.0 + depth, top, r.choice([1.0, 80.5, 640.0, 1180.0]), max(line[0] - top, 1.0))
            if shown and (node.tag != "#text" or node.text.strip())
            else None
        )
        return dataclasses.replace(
            node,
            styles=styles,
            rect=size,
            children=children,
            backend_node_id=r.randrange(10**6),
            was_visible=shown and r.random() < 0.1,
        )

    root = lay(snapshot.root, True, 0)
    return dataclasses.replace(snapshot, root=root, scroll_size=(1280, int(line[0])))
