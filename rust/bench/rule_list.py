"""The rules that rules.py looks at: for each a page, the line of Python and when it counts."""

from __future__ import annotations

from dataclasses import dataclass

import made_up

IMAGES, HIDDEN, COMPLETE = (
    "engine/extract/content_images.py",
    "engine/extract/hidden_text.py",
    "engine/extract/page_completeness.py",
)
TABLES, STATUTE = "engine/table/coverage.py", "engine/extract/statute_headings.py"
WAYS = ("plain", "chrome")


@dataclass(frozen=True)
class Rule:
    name: str
    body: str
    at: str
    when: str = "True"
    ways: tuple[str, ...] = WAYS


w = made_up.Maker(77_000)
MAIN = "engine/extract/outside_main.py"
PROSE = "".join(f"<p>{w.paragraph(3, 5)}</p>" for _ in range(8))


def _images(count: int, name: str, alt: str) -> str:
    return "".join(
        (
            f'<p><img src="https://cdn.example/{name.format(i)}" alt="{alt.format(i)}" '
            f"width=400 height=300></p>"
        )
        for i in range(count)
    )


def _rows(count: int, extra: str = "") -> str:
    return "".join(
        f"<tr {extra.format(i, 40 * i)}><td>{w.words(1, 2)}</td><td>{i + 3}</td></tr>"
        for i in range(count)
    )


def _table(rows: str, attrs: str = "") -> str:
    return f"<table {attrs}><tr><th>Basin</th><th>Depth</th></tr>{rows}</table>"


def _letters(count: int) -> str:
    text = " ".join(w.words(5, 9) for _ in range(12))[:count]
    return text[:-1].rstrip().ljust(count, "a")


# a row of a virtual list
WINDOW = 'data-index={0} style="position: absolute; transform: translateY({1}px)"'
OMITTED = ("if omitted := len(figures) - len(lines)", "len(figures) > len(lines)")
KEYS = "This gate opens with each of the following keys:"
LONG_LABEL = "Menu of the harbor kitchen with every dish for the cold season {0}"
MANY = "".join(f"<li>{w.words(1, 2)}</li>" for _ in range(400))  # labels: many words, no paragraph


def _product(offers: str, more: str = "") -> str:
    data = f'{{"@type": "Product", "name": "Alder lamp", "offers": [{offers}]{more}}}'
    return f'<script type="application/ld+json">{data}</script><h1>Alder lamp</h1>{PROSE}'


def _cafe(places: int, *, last: str) -> str:
    """A shop whose address is a place whose address is a place, and so on, up to `last`."""
    url = "https://site.example/#"
    post = '"@type": "PostalAddress", "streetAddress": "1 Pier Road", "addressLocality": "Basin"'
    items = [
        '{"@type": "CafeOrCoffeeShop", "name": "Harbor Cafe", "telephone": "+1 555 010 0100", '
        f'"@id": "{url}0", "address": {{"@id": "{url}{1 if places else last}"}}}}',
        *(
            f'{{"@type": "Place", "@id": "{url}{n}", '
            f'"address": {{"@id": "{url}{n + 1 if n < places else last}"}}}}'
            for n in range(1, places + 1)
        ),
        f'{{{post}, "@id": "{url}post"}}',
    ]
    data = f'{{"@context": "https://schema.org", "@graph": [{", ".join(items)}]}}'
    return f'<script type="application/ld+json">{data}</script><h1>Harbor Cafe</h1>{PROSE}'


PLACE = "engine/extract/place/fields.py"
NO_ADDRESS = (f'{PLACE}: return _postal(address["address"]', "hops == 0")
RULES: tuple[Rule, ...] = (
    # --- pictures
    Rule(
        "images-unlabelled-gallery",
        f"<h1>Alder</h1>{_images(4, 'photo-{0}.jpg', 'Alder basin {0}')}",
        f"{IMAGES}: figures = [(src, alt) for",
        "gallery and not any(named for _, named in photos.values())",
    ),
    Rule(
        "images-more-than-eight",
        f"<h1>Alder</h1>{PROSE}{_images(11, 'fare-table-{0}.png', 'Fares {0}')}",
        f"{IMAGES}: {OMITTED[0]}",
        "len(lines) == 8 and len(figures) > 8",
    ),
    Rule(
        "images-omitted-line",
        f"<h1>Alder</h1>{PROSE}{_images(9, 'menu-{0}.png', 'Menu {0}')}",
        f"{IMAGES}: more image references omitted.",
    ),
    Rule(
        "images-label-starts-with-subject",
        (f"<h1>Alder</h1>{PROSE}{_images(2, 'a{0}.jpg', LONG_LABEL)}"),
        f"{IMAGES}: if named or (not linked",
        (
            "named and len(label.split()) > 6 and _SUBJECT.match(label) and not "
            "_SUBJECT.search(parts[-1])"
        ),
    ),
    Rule(
        "images-over-the-character-cap",
        f"<h1>Alder</h1>{PROSE}{_images(4, 'price-list-{0}.png?v=' + 'k' * 420, 'Prices {0}')}",
        f"{IMAGES}: if len(lines) < _MAX_REFERENCES",
        "len(lines) < _MAX_REFERENCES and used + len(line) + 1 > _REFERENCE_CHARS",
    ),
    # --- hidden text
    Rule(
        "hidden-over-two-million",
        f"<p>Alder basin.</p><noscript><p>{'alder basin cobalt drift ' * 84_000}</p></noscript>",
        f"{HIDDEN}: if len(markup) > MAX_MARKUP",
        "len(markup) > MAX_MARKUP",
        ("chrome",),
    ),
    Rule(
        "hidden-no-paragraphs",
        (
            f"<h1>Alder</h1><p>{' '.join(w.words(6, 9) for _ in range(5))}</p><noscript><ul>"
            f"{MANY}</ul></noscript>"
        ),
        f"{HIDDEN}: SOME_GROWTH * few) and prose >= added",
        "more >= max(MIN_WORDS, SOME_GROWTH * few) and prose < added",
    ),
    Rule(
        "hidden-noscript-without-a-box",
        f"<p>Alder basin.</p><noscript>{PROSE}</noscript>",
        f"{HIDDEN}: parsed = tuple(_converted(node)",
        ways=("chrome",),
    ),
    Rule(
        "hidden-noscript-with-a-box",
        f"<p>Alder basin.</p><noscript data-box>{PROSE}</noscript>",
        f"{HIDDEN}: if noscript.rect is not None",
        "noscript.rect is not None",
        ("chrome",),
    ),
    # --- what has not loaded
    Rule(
        "missing-results-loading",
        (
            "<main><h1>Alder flights</h1><p>Searching for flights…</p><p>Basin to drift, two "
            "travellers.</p></main>"
        ),
        f'{COMPLETE}: return "results are still loading"',
    ),
    Rule(
        "missing-skeleton",
        f"<main><h1>Alder</h1><p>{w.words(8, 12)}</p><div class='card skeleton-line'></div></main>",
        f"{COMPLETE}: re.search(_SKELETON, node.attrs",
        "bool(re.search(_SKELETON, node.attrs.get('class', ''), re.I))",
    ),
    Rule(
        "missing-busy-main",
        f"<main aria-busy=true><h1>Alder</h1><p>{w.words(8, 12)}</p></main>",
        f"{COMPLETE}: or (node is main and",
        "node is main and node.attrs.get('aria-busy') == 'true'",
    ),
    Rule(
        "missing-list-not-loaded",
        (
            f"<main><h1>Alder</h1><p>{w.paragraph(2, 3)}</p><ul aria-live=polite "
            f"aria-label='Search results'></ul></main>"
        ),
        f"{COMPLETE}: return reason",
        "reason == 'the list has not loaded'",
    ),
    # --- rows that are not there
    Rule(
        "table-empty-with-total",
        f"<h1>Alder</h1>{PROSE}{_table('', 'aria-rowcount=40')}",
        f"{TABLES}: empty |= not coverage.count",
        "not coverage.count and bool(coverage.total)",
    ),
    Rule(
        "table-anchor-jump",
        (
            f"<h1>Alder</h1><div>{_table(_rows(4))}<p><a rel=next href='#part-two'>Next</a></p>"
            f"</div><h2 id=part-two>Basin</h2>{PROSE}"
        ),
        f"{TABLES}: return address == page_url",
        "address == page_url.partition('#')[0] and unquote(fragment) in anchors",
    ),
    Rule(
        "table-windowed-rows",
        f"<h1>Alder</h1>{PROSE}{_table(_rows(6, WINDOW))}",
        f'{TABLES}: return _Coverage(count, "rows"',
        "windowed",
        ("chrome",),
    ),
    Rule(
        "table-empty-benchmark",
        f"<h1>Alder</h1>{PROSE}<div>No benchmark data available.</div>",
        f"{TABLES}: == _EMPTY_BENCHMARK",
        "value.casefold().rstrip('.') == _EMPTY_BENCHMARK",
    ),
    Rule(
        "table-more-than-three-notices",
        f"<h1>Alder</h1>{PROSE}"
        + "".join(_table(_rows(n), f"aria-rowcount={n * 30}") for n in (2, 3, 4, 5, 6)),
        f"{TABLES}: shown = notices[:_MAX_NOTICES]",
        "len(notices) > _MAX_NOTICES",
    ),
    Rule(
        "table-fetched-of-total",
        (
            f"<h1>Alder</h1>{PROSE}<div><p>Fetched 50 of 1,240 total rows.</p>"
            f"{_table(_rows(6, WINDOW))}</div>"
        ),
        f"{TABLES}: if received and total and",
        "bool(received and total and counts.windowed and counts.count <= received <= total)",
        ("chrome",),
    ),
    Rule(
        "table-range-of-total",
        f"<h1>Alder</h1>{PROSE}<div>{_table(_rows(10))}<div>1-10 of 240</div></div>",
        f"{TABLES}: if first and last and total and",
        (
            "bool(first and last and total) and first <= last <= total and last - first + 1 == "
            "counts.count and counts.label == 'rows'"
        ),
    ),
    Rule(
        "list-range-of-total",
        (
            f"<h1>Alder</h1>{PROSE}<div><ul>"
            f"{''.join(f'<li>{w.words(3, 6)}</li>' for _ in range(10))}</ul><div>Showing 1 to "
            f"10 of 93 results</div></div>"
        ),
        f"{TABLES}: if first and last and total and",
        (
            "bool(first and last and total) and first <= last <= total and last - first + 1 == "
            "counts.count and counts.label == 'items'"
        ),
    ),
    # --- a statute's caption of at most 240 characters
    Rule(
        "caption-of-240",
        f"<h1>Alder code</h1><p><b>§ 12.<br>{_letters(240)}</b></p>{PROSE}",
        f"{STATUTE}: if len(lines) != 2 or not 0",
        "len(lines) == 2 and len(''.join(lines[1]).strip()) == 240",
    ),
    Rule(
        "caption-of-241",
        f"<h1>Alder code</h1><p><b>§ 13.<br>{_letters(241)}</b></p>{PROSE}",
        f"{STATUTE}: if len(lines) != 2 or not 0",
        "len(lines) == 2 and len(''.join(lines[1]).strip()) == 241",
    ),
    # --- facts of a product
    Rule(
        "shop-offer-range",
        _product(
            '{"@type": "AggregateOffer", "lowPrice": "10", "highPrice": "20", '
            '"priceCurrency": "USD"}, {"@type": "Offer", "lowPrice": "5"}'
        ),
        'engine/extract/product/reading.py: return ("From " if low else',
        "low",
    ),
    Rule(
        "shop-offer-price-spec",
        _product(
            '{"@type": "Offer", "priceCurrency": "USD", "priceSpecification": [{"price": '
            '"7"}, {"price": "5", "priceType": "ListPrice"}]}'
        ),
        "engine/extract/product/reading.py: price = prices.pop() if len(prices) == 1",
        "len(prices) == 1",
    ),
    Rule(
        "shop-offers-one-price",
        _product(
            ", ".join(
                (
                    f'{{"@type": "Offer", "price": "10", "priceCurrency": "USD", "seller": '
                    f'{{"name": "S{i}"}}}}'
                )
                for i in range(7)
            )
        ),
        "engine/extract/product/reading.py: additional offers omitted)",
        "len(records) > _MAX_OFFERS",
    ),
    Rule(
        "shop-offers-undeclared",
        _product(
            ", ".join(
                (
                    f'{{"@type": "Offer", "price": "{p}", "priceCurrency": "USD", "seller": '
                    f'{{"name": "S{i}"}}}}'
                )
                for i, p in enumerate(["10", "11", "call", "", "12", "13", "14"])
            )
        ),
        "engine/extract/product/reading.py: if len(priced) != len(records)",
        "len(priced) != len(records)",
    ),
    Rule(
        "shop-offers-many",
        _product(
            ", ".join(
                (
                    f'{{"@type": "Offer", "price": "{10 + i}", "priceCurrency": "USD", '
                    f'"seller": {{"name": "S{i}"}}}}'
                )
                for i in range(7)
            )
        ),
        "engine/extract/product/reading.py: additional offers omitted.",
        "len(offers) > _MAX_OFFERS",
    ),
    Rule(
        "shop-sellers-rising",
        _product(
            ", ".join(
                (
                    f'{{"@type": "Offer", "price": "{p}", "priceCurrency": "USD", "seller": '
                    f'{{"name": "{n}"}}}}'
                )
                for n, p in [("site.example", "10"), ("East", "11"), ("West", "13")]
            )
        ),
        "engine/extract/product/reading.py: high = max(prices",
    ),
    Rule(
        "shop-description-html",
        _product(
            '{"@type": "Offer", "price": "10"}', ', "description": "<p>Brass <b>shade</b></p>"'
        ),
        "engine/extract/product/reading.py: text = plain(html_tree(",
    ),
    # --- rules that only a whole page shows (added at the end; take over into bench/rules.py)
    Rule(
        "tree-media-nested-too-deep",
        "<style>"
        + "@media screen {" * 102
        + ".zz{display:none}"
        + "}" * 102
        + (
            "</style><table><tr><td><span class=zz>Alder</span><span>Basin</span></td><td>"
            "Cobalt</td></tr></table>"
        )
        + PROSE,
        "engine/http_first/cell_variants.py: yield from _rules(body, width, counter)",
        "True",
        ("plain",),
    ),
    Rule(
        "tree-style-sheets-over-budget",
        "<style>.zz{display:none}</style><style>/*"
        + "a" * 2_000_001
        + (
            "*/</style><table><tr><td><span class=zz>Alder</span><span>Basin</span></td><td>"
            "Cobalt</td></tr></table>"
        )
        + PROSE,
        "engine/http_first/cell_variants.py: if budget < 0:",
        "budget < 0",
        ("plain",),
    ),
    Rule(
        "tree-media-name-unknown",
        (
            "<style>@media only alder basin (min-width: 10px) {.zz{display:none}}</style>"
            "<table><tr><td><span class=zz>Alder</span><span>Basin</span></td><td>Cobalt</td>"
            "</tr></table>"
        )
        + PROSE,
        "engine/http_first/cell_variants.py: if name and not re.fullmatch",
        "bool(name) and not re.fullmatch(r'[\\w-]+', name)",
        ("plain",),
    ),
    Rule(
        "tree-two-displays-one-breakpoint",
        (
            "<table><tr><td><span class='d-md-none d-md-block'>Alder</span><span "
            "class='d-md-block d-md-none'>Basin</span></td><td>Cobalt</td></tr></table>"
        )
        + PROSE,
        "engine/http_first/cell_variants.py: best = (floor, found[2] ==",
        "best is not None and floor == best[0] and best[1] != (found[2] == 'none')",
        ("plain",),
    ),
    Rule("place-address-is-the-place-itself", _cafe(0, last="0"), *NO_ADDRESS),
    Rule("place-two-places-name-each-other", _cafe(1, last="0"), *NO_ADDRESS),
    Rule("place-address-behind-five-places", _cafe(5, last="post"), *NO_ADDRESS),
    Rule(
        "place-address-behind-four-places",
        _cafe(4, last="post"),
        f'{PLACE}: country = address.get("addressCountry")',
        "hops == 0 and 'streetAddress' in address",
    ),
    Rule(
        "box-names-a-function",
        PROSE
        + "<dl><dt class='sig sig-object' id='alder.basin'><span class='sig-name'>basin</span>"
        "<span class='sig-paren'>(</span><em>depth</em><span class='sig-paren'>)</span></dt>"
        f"<dd><p>{w.paragraph(2, 3)}</p></dd></dl>"
        "<div class='tsd-signature' id='post'>basin(depth): Harbor</div>",
        "engine/extract/page_controls.py: names -= {",
        "node.attrs.get('id') == 'post'",
    ),
    Rule(
        "box-signs-a-message",
        PROSE + "<div class='postSignature owner'>Mia of the alder basin</div>" + PROSE,
        "engine/extract/page_controls.py: size = subtree_stats(node)",
        "'signature' in names and limit == 600",
    ),
    Rule(
        "button-is-a-card",
        PROSE
        + "<div><button><h2>Alder kettle</h2><p>Holds two litres</p></button>"
        + "<button disabled><h2>Birch kettle</h2><p>Holds two litres of water for the harbour"
        + "</p><p>Back in stock in spring</p></button></div>",
        'engine/extract/content_buttons.py: return replace(node, tag="div")',
        "'disabled' in node.attrs",
    ),
    Rule(
        "button-is-a-filter",
        PROSE + "<button aria-pressed=false><h3>Kettles</h3><p>24 results</p></button>",
        "engine/extract/content_buttons.py: titled = shown.headings",
        "'aria-pressed' in node.attrs and shown.headings and shown.others",
    ),
    Rule(
        "button-is-a-fare-with-its-day",
        PROSE + "<button><h3>Coast line</h3><time datetime=2026-11-09>Nov 9, 2026</time>"
        "<p>$49.50</p><p>Departs 7:30 PM</p></button>",
        "engine/extract/distiller.py: elif not schedule_label(node, ctx.in_link):",
        "node.tag == 'button' and card.tag == 'div'",
    ),
    Rule(
        "chrome-head-before-the-main-text",
        (
            "<section><header><table><tr><td>Cobalt 1910</td></tr></table>"
            "<h2>Chrome.head.before.main"
            "</h2><p>Moves crates.</p></header><article>"
        )
        + PROSE
        + "</article></section>",
        f'{MAIN}: return Node("div", children=(head, *after, main)',
        "len(blocks) >= 1",
    ),
    Rule(
        "chrome-head-named-by-the-address",
        (
            "<section><header><div>named::by::the::address</div><p>Moves crates.</p>"
            "</header><article>"
        )
        + PROSE
        + "</article></section>",
        f'{MAIN}: return Node("div", children=(head, *after, main)',
        "'named' in address",
    ),
    Rule(
        "chrome-head-of-a-class-reference",
        "<section><div><b>Cobalt</b><p>chrome::head::reference Alder</p></div><article>"
        + PROSE
        + "</article></section>",
        f'{MAIN}: return Node("div", children=(head, *after, main)',
        "named.tag == 'p'",
    ),
    Rule(
        "chrome-head-without-its-links",
        (
            "<section><div><h1>Chrome.head.links</h1><div><a href=/1>Cobalt one</a></div><p>Moves "
            "<a href=/2>crates</a>.</p></div><p>Dune ember.</p><p>Cobalt for one dollar.</p>"
            "<div><p>Dune letter</p><form><input></form></div><div><h3><a href=/3>Ember tale"
            "</a></h3><p>Fjord teaser.</p></div><article>"
        )
        + PROSE
        + "</article></section>",
        f"{MAIN}: tags = {{node.tag for node in walk(block)}}",
        "any(n.tag == 'h3' for n in walk(block))",
    ),
    Rule(
        "chrome-head-in-one-block",
        (
            "<div><div>Chrome.head.block</div><p>Moves crates.</p><p>Dune <a href=/1>ember</a> "
            "<code>lift()</code></p><p>Cobalt <a href=/2>offer</a></p><h2><a href=/3>Fjord tale"
            "</a></h2><p>Grove teaser.</p></div><div>"
        )
        + PROSE
        + "</div>",
        f"{MAIN}: after = _described(node.children[at + 1 :])",
        "any(n.tag == 'h2' for n in node.children[at + 1 :])",
    ),
    Rule(
        "chrome-no-head-because-the-address-says-more-than-alder-js",
        "<div><h1>Alder.js</h1></div><p>Cobalt for one dollar.</p><div>" + PROSE + "</div>",
        f"{MAIN}: words = _words(found[0])",
        "text == 'Alder.js'",
    ),
    Rule(
        "chrome-no-head-logo",
        (
            "<div><h1><a href=/>Chrome.no.head.logo</a></h1></div>"
            "<p>Cobalt for one dollar.</p><div>"
            "<p>Dune letter</p><form><input></form></div><div><h3><a href=/3>Ember tale</a>"
            "</h3><p>Fjord teaser.</p></div><div>"
        )
        + PROSE
        + "</div>",
        f'{MAIN}: if node.tag in {{"#text", "a"}}',
        "node.tag == 'a' and node.attrs.get('href') == '/'",
    ),
    Rule(
        "chrome-no-head-plain-title",
        (
            "<header><h1>Alder basin</h1></header><p>Cobalt for one dollar.</p><div>"
            "<p>Dune letter</p><form><input></form></div><div><h3><a href=/3>Ember tale</a>"
            "</h3><p>Fjord teaser.</p></div><div>"
        )
        + PROSE
        + "</div>",
        f"{MAIN}: found = _QUALIFIED.match(text)",
        "text == 'Alder basin'",
    ),
    Rule(
        "chrome-no-head-related-story",
        (
            "<div><h2>The alder count</h2><p>Cobalt met.</p></div><p>Cobalt for one dollar."
            "</p><div><p>Dune letter</p><form><input></form></div><div><h3>"
            "<a href=/3>Ember tale</a></h3><p>Fjord teaser.</p></div><div>"
        )
        + PROSE
        + "</div>",
        f"{MAIN}: found = _QUALIFIED.match(text)",
        "text == 'The alder count'",
    ),
    Rule(
        "chrome-no-head-own-title",
        (
            "<div><span>Chrome.no.head.title</span></div><p>Cobalt for one dollar.</p><div>"
            "<p>Dune letter</p><form><input></form></div><div><h3><a href=/3>Ember tale</a>"
            "</h3><p>Fjord teaser.</p></div><div><h1>Ember grove</h1>"
        )
        + PROSE
        + "</div>",
        f"{MAIN}: titles = [n for n in walk(main) if n.tag in _TITLES]",
        "sum(n.tag == 'h1' for n in walk(main)) == 1",
    ),
    Rule(
        "chrome-links-inside-a-heading",
        (
            "<main><h3><div width=100>in <a href=/1>Cobalt</a> <a href=/2>line 7</a></div>"
            "<code>lift</code></h3>"
        )
        + PROSE
        + "</main>",
        "engine/extract/distiller.py: return score >= 3",
        "around.heading and density > 0.6 and score == 1.5",
        ("chrome",),
    ),
    Rule(
        "chrome-aside-of-versions",
        (
            "<main><div><h1>Alder basin</h1><div role=complementary><span>Cobalt 8.0+</span>"
            "<span>Dune 2.1-4.0</span></div></div><div>"
        )
        + PROSE
        + "</div></main>",
        "engine/extract/distiller.py: return density > 0.6 or positioned or peripheral",
        "around.main and not in_content",
    ),
    Rule(
        "chrome-aside-promotion",
        (
            "<main><div><h1>Alder basin</h1><div role=complementary>"
            "<p>Cobalt for half today.</p></div></div><div>"
        )
        + PROSE
        + "</div></main>",
        "engine/extract/distiller.py: pieces = [text for item in walk(node)",
        "any(n.text == 'Cobalt for half today.' for n in walk(node))",
    ),
    Rule(
        "chrome-aside-sign-up",
        (
            "<main><div><h1>Alder basin</h1><div role=complementary><p>Get the dune letter."
            "</p><button>Sign up</button></div></div><div>"
        )
        + PROSE
        + "</div></main>",
        "engine/extract/distiller.py: pieces = [text for item in walk(node)",
        "any(n.text == 'Get the dune letter.' for n in walk(node))",
    ),
    Rule(
        "chrome-aside-cookies",
        (
            "<main><div><h1>Alder basin</h1><div role=complementary><p>Ember uses cookies."
            "</p><button>Accept</button></div></div><div>"
        )
        + PROSE
        + "</div></main>",
        "engine/extract/distiller.py: pieces = [text for item in walk(node)",
        "any(n.text == 'Ember uses cookies.' for n in walk(node))",
    ),
    Rule(
        "entry-called-as-its-id-or-class",
        PROSE
        + "<div width=200 id='basin-set_cookie'>set_cookie(depth)</div>"
        + "<div id='basin-share'>share(depth) opens</div><p class='member share'>share(it)</p>"
        + "<div aria-label='share method'>share(it) waits</div><p class=follow>follow(12)</p>"
        + "<div class='copyright'>copyright(c) Alder</div><div class='share'>Do reshare(it)</div>"
        + PROSE,
        'engine/extract/article_body.py: return ""',
        "part in {'set_cookie', 'share'}",
    ),
    Rule(
        "box-of-the-site-named-by-id-or-label",
        PROSE
        + "<div id=share>Do tell a friend</div><div id='share-buttons'>Tell of this</div>"
        + "<div aria-label='Share this article'>Tell your friends now</div>"
        + "<div id=newsletter>Our weekly letter in your inbox</div><div id=subscribe>Updates</div>"
        + "<div id=footer>Alder Ltd, all rights reserved</div><div class=Share>Share this</div>"
        + "<div class=share>share: by mail or print</div>"
        + "<div class=copyright>Terms at alder.example/copyright apply</div>"
        + "<a href='#page-content'>Skip to content</a> <a href='#tab-specs'>Specs</a>"
        + "".join(
            f"<div class=wrap id='{x}'>Alder {x}</div>"
            for x in ("page-header", "page-content", "page-footer", "tab-specs", "tab-share")
        )
        + "".join(f"<li class=share id='row-{i}-share'>Share reply {i}</li>" for i in range(5))
        + PROSE,
        "engine/extract/page_controls.py: and bool(_words(site_names(node, _named(node))) & names",
        "not node.attrs.get('class')",
    ),
    Rule(
        "entry-called-menu",
        PROSE + "<section><div id='basin-menu'>menu(<a href='/t/a'>Alder</a>, <a href='/t/b'>Birch"
        "</a>)</div></section><section><div class='site-menu'><a href='/t/a'>Alder</a> "
        "<a href='/t/b'>Birch</a></div></section>" + PROSE,
        "engine/extract/page_controls.py: and bool(_words(site_names(node, _named(node))) & _MENU",
        "not _words(site_names(node, _named(node))) & _MENU_NAMES",
    ),
    Rule(
        "entry-called-nav-outside-the-story",
        "<meta property='og:title' content='The alder basin at noon'><div><h1>The alder basin at "
        f"noon</h1>{PROSE}</div><div><div id='basin-nav'>nav("
        + ", ".join(f"<a href='/t/{i}'>Alder{i}</a>" for i in range(5))
        + ")</div>"
        + PROSE
        + "</div>",
        "engine/extract/article_chrome.py: if menu and linked >= length * 0.5",
        "menu and len(targets) >= 4 and not _split(node, site=True) & _MENU",
    ),
    Rule(
        "list-between-two-sentences",
        "<meta property='og:type' content='article'>"
        + PROSE
        + "".join(
            f"<section><p>{intro}</p> <ul>"
            + "".join(f"<li><a href='/k/{i}'>{w.words(n, n)}</a></li>" for i, n in enumerate(long))
            + f"</ul>{after}</section>"
            for intro, after, long in (
                (
                    KEYS,
                    "<p>Whoever holds a key must carry a permit.</p>",
                    (8, 8, 4),
                ),
                (KEYS, f"<p>{KEYS}</p>", (6, 6, 6, 6)),
                (KEYS, "", (8, 8, 4)),
                (KEYS, "<p>All keys</p>", (8, 8, 4)),
                ("Read more on this:", f"<p>{KEYS}</p>", (8, 8, 4)),
                (
                    KEYS.replace("with each", "<a href='/x'>with each</a>"),
                    f"<p>{KEYS}</p>",
                    (8, 8, 4),
                ),
            )
        )
        + "<aside><p>Here are some more stories you might want to read:</p><ul>"
        + "".join(f"<li><a href='/s/{i}'>{w.words(8, 9)}</a></li>" for i in range(5))
        + f"</ul></aside><div class='site-menu'><p>{KEYS}</p><ul><li>Alder</li></ul><p>{KEYS}</p>"
        + "<ul>"
        + "".join(f"<li><a href='/m/{i}'>{w.words(4, 5)}</a></li>" for i in range(9))
        + "</ul></div>",
        "engine/extract/story_lists.py: return bool(lists) and len(_links(node, page))",
        "lists and len(_links(node, page)) - inside < _MIN_CARDS",
    ),
    Rule(
        "copies-in-bare-wrappers",
        PROSE
        + "".join(
            f"<span><div class='operation'><b>{path}</b><div>Opens every gate of the basin named "
            "in the request</div></div></span>"
            for path in ("/by-array", "/by-list", "/by-list")
        ),
        "engine/extract/repeated_blocks.py: return frozenset(key for key, inner in held",
        "len(alike) > 1",
    ),
    Rule(
        "prose-beside-code-named-copy",
        f"<section><div class='body-copy'><p>{w.paragraph(2, 3)}</p></div>"
        "<p class='member copy'>copy(depth)</p><div class=copy>Copied to it</div>"
        + "".join(
            f"<div class='{name}'><span>Copy</span> <span>Copy code to clipboard</span> "
            "<span>Code copied to clipboard</span></div>"
            for name in ("copy-button", "copy-tooltip", "code-toolbar-header")
        )
        + "<div class=toolbar><a href='#a'>Alder</a> <a href='#b'>Birch</a> <a href='/ask'>Ask an "
        "assistant about this example</a></div><pre>basin.open(depth)</pre></section>" + PROSE,
        "engine/extract/code/blocks.py: return not all(map(_COPY.search, named))",
        "all(map(_COPY.search, named)) and len(text_content(node).strip()) > _CONTROL_LABEL",
    ),
)
