"""Shop rows are a seeded 10-and-10 draw, then a specification question and a price."""

from __future__ import annotations

import gzip
import random
from collections.abc import Callable
from urllib.parse import urlsplit

import pytest
from evals.capability import shops_b3
from evals.capability.network import DownloadFailed, PoolError, Reject, TooManyRequests
from evals.capability.shops_b3 import (
    BILLIONS_CSV,
    PageView,
    ShopRun,
    SpecRow,
    choose,
    decode_sitemap,
    distinct_products,
    draw_retailers,
    looks_like_product,
    parse_retailers,
    product_pages,
    product_urls,
    retailer_pages,
    shop_candidates,
    shop_hosts,
)

CSV = """notes
Retailer,Domain,Classification
Alpha,alpha.example,Accessible
Beta,beta.example,Blocked
Gamma,gamma.example,Accessible
Delta,delta.example,Accessible
"""

SITEMAP = """<?xml version="1.0"?>
<urlset>
  <url><loc>https://alpha.example/products/b</loc></url>
  <url><loc>https://alpha.example/products/a</loc></url>
  <url><loc>https://alpha.example/products/a</loc></url>
  <url><loc>https://alpha.example/cart</loc></url>
  <url><loc>https://alpha.example/products/c</loc></url>
</urlset>
"""


def test_the_billions_sheet_is_the_named_source() -> None:
    assert BILLIONS_CSV.startswith("https://docs.google.com/spreadsheets/d/")
    assert BILLIONS_CSV.endswith("/export?format=csv")


def test_retailers_are_split_ten_and_ten_and_denied_hosts_are_out() -> None:
    rows = [f"Shop {i},shop-{i}.example,Accessible" for i in range(4)] + [
        f"Other {i},other-{i}.example,Blocked" for i in range(20)
    ]
    text = "Retailer,Domain,Classification\n" + "\n".join(rows)
    retailers = parse_retailers(text)
    known = frozenset(f"shop-{i}.example" for i in range(4))
    drawn = draw_retailers(
        retailers, known, blocked=lambda host: host == "shop-0.example", rng=random.Random(1)
    )
    assert (drawn.catalog, drawn.other) == (3, 17)
    assert len(drawn.retailers) == 20
    assert sum(item.host in known for item in drawn.retailers) == 3
    assert all(item.host != "shop-0.example" for item in drawn.retailers)


def test_a_short_shop_stratum_stops_the_draw() -> None:
    retailers = parse_retailers(CSV)
    with pytest.raises(PoolError, match="shop stratum short"):
        draw_retailers(
            retailers,
            frozenset({"alpha.example"}),
            blocked=lambda _host: False,
            rng=random.Random(0),
        )


INDEX = """<?xml version="1.0"?>
<sitemapindex>
  <sitemap><loc>https://alpha.example/products.xml</loc></sitemap>
  <sitemap><loc>https://alpha.example/pages.xml</loc></sitemap>
</sitemapindex>
"""


def test_a_sitemap_index_is_not_a_list_of_product_pages() -> None:
    assert product_urls(INDEX) == []


def test_product_urls_are_sorted_and_deduped() -> None:
    assert product_urls(SITEMAP) == [
        "https://alpha.example/products/a",
        "https://alpha.example/products/b",
        "https://alpha.example/products/c",
    ]


def test_the_question_is_a_spec_row_and_price_is_separate() -> None:
    page = PageView(
        url="https://alpha.example/products/a",
        title="Wool coat",
        specs=(
            SpecRow("Color", "Wool coat"),
            SpecRow("Price", "40.00"),
            SpecRow("Material", "wool"),
            SpecRow("Origin", "Lisbon"),
        ),
        price="40.00",
        currency="USD",
    )
    chosen = choose(page, random.Random(0))
    assert chosen.label in {"Material", "Origin"}
    assert chosen.label not in page.url and chosen.value not in page.title
    assert "40.00" not in chosen.question
    assert chosen.price_question.startswith("What is the price")
    assert chosen.price == "40.00"


def test_stock_and_delivery_rows_are_not_the_stable_fact() -> None:
    page = PageView(
        url="https://alpha.example/products/a",
        title="Wool coat",
        specs=(
            SpecRow("Stock", "12"),
            SpecRow("Availability", "In stock"),
            SpecRow("Delivery", "Tuesday"),
            SpecRow("Price", "40.00"),
            SpecRow("Material", "merino"),
        ),
        price="40.00",
        currency="USD",
    )
    labels = {choose(page, random.Random(seed)).label for seed in range(12)}
    assert labels == {"Material"}


def test_a_page_without_a_structured_price_keeps_its_spec() -> None:
    page = PageView(
        url="https://alpha.example/products/a",
        title="Wool coat",
        specs=(SpecRow("Material", "merino"),),
        price=None,
        currency=None,
    )
    chosen = choose(page, random.Random(0))
    assert chosen.label == "Material"
    assert chosen.price_available is False


def test_a_page_that_needs_a_zip_or_a_login_is_rejected() -> None:
    page = PageView(
        url="https://alpha.example/products/a",
        title="Coat",
        specs=(SpecRow("Material", "wool"),),
        price="10.00",
        currency="USD",
        needs_zip=True,
    )
    with pytest.raises(Reject, match="ZIP"):
        choose(page, random.Random(0))


def test_gzip_sitemap_bytes_decode_to_product_pages() -> None:
    assert product_urls(decode_sitemap(gzip.compress(SITEMAP.encode()))) == [
        "https://alpha.example/products/a",
        "https://alpha.example/products/b",
        "https://alpha.example/products/c",
    ]


def test_an_index_is_followed_one_level_and_a_grandchild_is_not() -> None:
    calls: list[str] = []

    def fetch(url: str) -> str:
        calls.append(url)
        if url.endswith("/sitemap.xml"):
            return (
                "<sitemapindex><sitemap>"
                "<loc>https://alpha.example/child.xml</loc></sitemap></sitemapindex>"
            )
        if url.endswith("child.xml"):
            return (
                "<sitemapindex><sitemap>"
                "<loc>https://alpha.example/grand.xml</loc></sitemap></sitemapindex>"
            )
        raise Reject("product sitemap refused")

    with pytest.raises(Reject, match="no product sitemap"):
        retailer_pages(fetch, "alpha.example", None)
    assert "https://alpha.example/child.xml" in calls
    assert "https://alpha.example/grand.xml" not in calls


def test_a_refused_sitemap_uses_the_category_page() -> None:
    def fetch(_url: str) -> str:
        raise Reject("product sitemap refused")

    links = [f"https://alpha.example/products/{name}" for name in "abcd"]
    assert retailer_pages(fetch, "alpha.example", lambda _host: links) == sorted(links)


def test_a_rejected_page_draws_the_next_url_from_that_retailer() -> None:
    rows = [f"Shop {i},shop-{i}.example,x" for i in range(20)]
    text = "Retailer,Domain\n" + "\n".join(rows)
    state = {"n": 0}

    def fetch(url: str) -> str:
        if not url.endswith("/sitemap.xml"):
            raise Reject("product sitemap refused")
        host = urlsplit(url).hostname
        locs = "".join(f"<url><loc>https://{host}/products/{i}</loc></url>" for i in range(4))
        return f"<urlset>{locs}</urlset>"

    found = shop_candidates(
        fetch, text, "# none\n", lambda _host: False, random.Random(0), ShopRun(kept=state)
    )
    first = next(found)
    second = next(found)
    assert urlsplit(first.url).hostname == urlsplit(second.url).hostname
    state["n"] += 1
    third = next(found)
    state["n"] += 1
    _fourth = next(found)
    state["n"] += 1
    later = next(found)
    assert urlsplit(later.url).hostname != urlsplit(third.url).hostname


def test_shop_hosts_match_without_www() -> None:
    text = 'hosts = ["www.alpha.example", "beta.example"]\n'
    assert shop_hosts(text) == frozenset({"alpha.example", "beta.example"})


def test_a_sitemap_that_answers_a_server_error_is_skipped() -> None:
    # Pilot 2026-12-10: one retailer's sitemap answered HTTP 500 on every retry, and the draw
    # paused every three minutes instead of trying the retailer's other sitemaps.
    def fetch(url: str) -> str:
        if url.endswith("/sitemap.xml"):
            raise DownloadFailed("HTTP 500; pause and retry with the same seed")
        if url.endswith("/robots.txt"):
            return "Sitemap: https://alpha.example/products.xml"
        if url.endswith("/products.xml"):
            return SITEMAP
        raise Reject("product sitemap refused")

    pages = retailer_pages(fetch, "alpha.example", None)
    assert "https://alpha.example/products/a" in pages


def test_a_retailer_whose_sitemaps_stall_falls_back_to_its_category_page() -> None:
    # Pilot 2026-12-10: rei.com sent no byte for 45 s to robots.txt and both sitemap URLs, on
    # every retry, so the draw paused every three minutes with no end.
    def fetch(url: str) -> str:
        raise DownloadFailed("HTTP transfer failed; pause and retry with the same seed")

    links = [f"https://alpha.example/products/{name}" for name in "abcd"]
    assert retailer_pages(fetch, "alpha.example", lambda _host: links) == sorted(links)


@pytest.mark.parametrize(
    ("url", "product"),
    [
        ("https://shop.example/p/Cordless-Drill/312345678", True),
        ("https://shop.example/pd/Fridge-36-in/1000123", True),
        ("https://shop.example/ip/Kettle/555123", True),
        ("https://shop.example/dp/B0ABCDEF12", True),
        ("https://shop.example/products/wool-coat", True),
        ("https://shop.example/site/tv-65/6501234.p?skuId=6501234", True),
        ("https://shop.example/l/Bellevue/WA/Bellevue/98004/4703", False),
        ("https://shop.example/b/Appliances/N-5yc1vZbv1w", False),
        ("https://shop.example/c/kitchen", False),
        ("https://shop.example/", False),
    ],
)
def test_only_product_shaped_links_count_as_product_pages(url: str, product: bool) -> None:
    # Pilot 2026-12-11: Home Depot has no product sitemap, so its home page links were used,
    # and every one was a store-locator (/l/) or browse (/b/) page. 34 W1 attempts read pages
    # with no specification row, some of them the site's error page.
    assert looks_like_product(url) is product


def test_a_home_page_without_products_follows_its_category_pages() -> None:
    def fetch(_url: str) -> str:
        raise Reject("product sitemap refused")

    home = [
        "https://shop.example/l/Bellevue/WA/Bellevue/98004/4703",
        "https://shop.example/b/Tools/N-1",
        "https://shop.example/b/Appliances/N-2",
        "https://shop.example/p/Hammer/100001",
    ]
    reads: list[str] = []

    def links(where: str) -> list[str]:
        reads.append(where)
        if where == "shop.example":
            return home
        dept = where.rsplit("/", 2)[-2]
        return [f"https://shop.example/p/{dept}-{n}/20000{n}" for n in range(2)]

    pages = retailer_pages(fetch, "shop.example", links)
    assert reads == [
        "shop.example",
        "https://shop.example/b/Appliances/N-2",
        "https://shop.example/b/Tools/N-1",
    ]
    assert all(looks_like_product(page) for page in pages)
    assert "https://shop.example/l/Bellevue/WA/Bellevue/98004/4703" not in pages
    assert len(pages) == 5


def test_at_most_three_category_pages_are_read() -> None:
    def fetch(_url: str) -> str:
        raise Reject("product sitemap refused")

    reads: list[str] = []

    def links(where: str) -> list[str]:
        reads.append(where)
        return (
            [f"https://shop.example/b/Dept-{n}" for n in range(6)]
            if where == "shop.example"
            else []
        )

    with pytest.raises(Reject, match="no product sitemap"):
        retailer_pages(fetch, "shop.example", links)
    assert len(reads) == 4


def test_a_home_page_with_products_reads_no_category_page() -> None:
    def fetch(_url: str) -> str:
        raise Reject("product sitemap refused")

    reads: list[str] = []
    home = [f"https://shop.example/p/Item/{n}" for n in range(3)] + ["https://shop.example/b/Tools"]

    def links(where: str) -> list[str]:
        reads.append(where)
        return home

    assert retailer_pages(fetch, "shop.example", links) == sorted(home[:3])
    assert reads == ["shop.example"]


def test_sitemap_store_and_browse_pages_are_not_drawn() -> None:
    # Overnight pilot 2026-12-11: Home Depot's sitemaps gave store-locator (/l/) and browse (/b/)
    # pages after the home-page fix, and every one was rejected.
    urls = [
        "https://shop.example/l/Bellevue/WA/Bellevue/98004/4703",
        "https://shop.example/b/Appliances/N-5yc1vZbv1w",
        "https://shop.example/p/Drill/312345678",
        "https://shop.example/p/Saw/312345679",
    ]
    assert product_pages(urls) == urls[2:]


def test_a_sitemap_without_product_markers_keeps_its_item_pages() -> None:
    urls = [
        "https://shop.example/wool-coat-blue",
        "https://shop.example/collections/coats",
        "https://shop.example/pages/about",
        "https://shop.example/linen-shirt",
    ]
    assert product_pages(urls) == [
        "https://shop.example/wool-coat-blue",
        "https://shop.example/linen-shirt",
    ]


def test_a_sitemap_with_too_few_products_falls_back_to_the_category_page() -> None:
    def fetch(url: str) -> str:
        if url.endswith("/sitemap.xml"):
            return "<urlset><url><loc>https://alpha.example/l/Store/1</loc></url></urlset>"
        raise Reject("product sitemap refused")

    links = [f"https://alpha.example/products/{name}" for name in "abc"]
    assert retailer_pages(fetch, "alpha.example", lambda _host: links) == sorted(links)


def test_home_page_products_come_before_sitemap_pages_without_a_product_marker() -> None:
    # Overnight pilot 2026-12-11: Home Depot's sitemaps gave collection pages; its home page
    # linked real /p/ products.
    def fetch(url: str) -> str:
        if url.endswith("/sitemap.xml"):
            locs = "".join(
                f"<url><loc>https://alpha.example/collection/Set-{n}/{n}</loc></url>"
                f"<url><loc>https://alpha.example/item-{n}</loc></url>"
                for n in range(3)
            )
            return f"<urlset>{locs}</urlset>"
        raise Reject("product sitemap refused")

    home = [f"https://alpha.example/p/Drill/{n}" for n in range(3)]
    assert retailer_pages(fetch, "alpha.example", lambda _where: home) == home


def test_sitemap_item_pages_are_the_last_resort() -> None:
    def fetch(url: str) -> str:
        if url.endswith("/sitemap.xml"):
            locs = "".join(
                f"<url><loc>https://alpha.example/collection/Set-{n}/{n}</loc></url>"
                f"<url><loc>https://alpha.example/item-{n}</loc></url>"
                for n in range(3)
            )
            return f"<urlset>{locs}</urlset>"
        raise Reject("product sitemap refused")

    def nothing(_where: str) -> list[str]:
        raise Reject("visitor check")

    assert retailer_pages(fetch, "alpha.example", nothing) == [
        f"https://alpha.example/item-{n}" for n in range(3)
    ]


def test_tracking_parameters_do_not_make_a_new_product() -> None:
    # Pilot 2026-12-12: Home Depot's home page linked one product three times.
    urls = [
        "https://www.shop.example/p/Drill/312?MERCH=REC-a",
        "https://www.shop.example/p/Drill/312?MERCH=REC-b",
        "https://shop.example/p/Drill/312/",
        "https://shop.example/ip/item?pid=7&ref=x",
        "https://shop.example/ip/item?pid=8",
    ]
    found = distinct_products(urls)
    assert len(found) == 3
    assert sum("/p/Drill/312" in url for url in found) == 1


def test_long_or_multi_line_spec_rows_are_not_asked() -> None:
    junk = (
        SpecRow("x" * 61, "20 V"),
        SpecRow("Battery\nType", "Li-ion"),
        SpecRow("Voltage", "v" * 121),
    )
    page = PageView("https://shop.example/p/1", "Drill", junk, None, None)
    with pytest.raises(Reject, match="no specification row"):
        choose(page, random.Random(0))
    good = PageView(
        "https://shop.example/p/1", "Drill", (*junk, SpecRow("Chuck Size", "1/2 in.")), None, None
    )
    assert choose(good, random.Random(0)).label == "Chuck Size"


def test_a_retailer_whose_pages_run_out_is_dropped_and_the_row_moves_on() -> None:
    rows = [f"Shop {i},shop-{i}.example,x" for i in range(20)]
    text = "Retailer,Domain\n" + "\n".join(rows)
    report: dict[str, int] = {}

    def fetch(url: str) -> str:
        if not url.endswith("/sitemap.xml"):
            raise Reject("product sitemap refused")
        host = urlsplit(url).hostname
        locs = "".join(f"<url><loc>https://{host}/products/{i}</loc></url>" for i in range(3))
        return f"<urlset>{locs}</urlset>"

    found = shop_candidates(
        fetch,
        text,
        "# none\n",
        lambda _host: False,
        random.Random(0),
        ShopRun(kept={"n": 0}, report=report),
    )
    first_host = urlsplit(next(found).url).hostname
    for _ in range(2):
        next(found)
    assert urlsplit(next(found).url).hostname != first_host
    assert report["dropped"] == 1


def test_seeded_reserves_fill_only_missing_slots_and_reach_sixty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sheet = "Retailer,Domain\n" + "\n".join(f"Shop {i},s{i}.example" for i in range(25))
    visited: list[str] = []

    def pages(_fetch: object, host: str, _category: object) -> list[str]:
        visited.append(host)
        if len(visited) == 2:
            raise Reject("no product sitemap")
        return [f"https://{host}/p/{i}" for i in range(4)]

    monkeypatch.setattr("evals.capability.shops_b3.retailer_pages", pages)

    def draw(seed: int) -> list[str]:
        visited.clear()
        state = {"n": 0}
        stream = shop_candidates(
            lambda _: pytest.fail("unexpected fetch"),
            sheet,
            'hosts = ["s0.example"]',
            lambda host: host == "s1.example",
            random.Random(seed),
            ShopRun(kept=state),
        )
        kept = []
        for candidate in stream:
            if candidate.label == "Shop 0" and kept:
                continue  # Only the first product from this catalog retailer qualifies.
            kept.append(candidate.url)
            state["n"] += 1
        assert len(kept) == 60
        assert len(set(visited)) == len(visited) == 22 and "s1.example" not in visited
        assert visited[0] == "s0.example"
        assert [urlsplit(url).hostname for url in kept[:4]] == [
            visited[0],
            visited[2],
            visited[2],
            visited[3],
        ]
        return kept

    assert draw(23) == draw(23) != draw(24)


def test_a_small_plan_takes_one_page_per_retailer() -> None:
    rows = [f"Shop {i},shop-{i}.example,x" for i in range(20)]
    text = "Retailer,Domain\n" + "\n".join(rows)
    state = {"n": 0}

    def fetch(url: str) -> str:
        if not url.endswith("/sitemap.xml"):
            raise Reject("product sitemap refused")
        host = urlsplit(url).hostname
        locs = "".join(f"<url><loc>https://{host}/products/{i}</loc></url>" for i in range(4))
        return f"<urlset>{locs}</urlset>"

    found = shop_candidates(
        fetch,
        text,
        "# none\n",
        lambda _host: False,
        random.Random(0),
        ShopRun(kept=state, per_retailer=1),
    )
    hosts = []
    for _ in range(3):
        hosts.append(urlsplit(next(found).url).hostname)
        state["n"] += 1
    assert len(set(hosts)) == 3


def test_a_large_sitemap_index_is_read_only_to_a_bound_product_sitemaps_first() -> None:
    children = [f"https://big.example/sitemap-blog-{i}.xml" for i in range(40)]
    children += [f"https://big.example/sitemap-products-{i}.xml" for i in range(40)]
    index = "<sitemapindex>" + "".join(f"<sitemap><loc>{c}</loc></sitemap>" for c in children)
    index += "</sitemapindex>"
    fetched: list[str] = []

    def fetch(url: str) -> str:
        fetched.append(url)
        if url == "https://big.example/sitemap.xml":
            return index
        if "products" in url:
            n = url.rsplit("-", 1)[1].split(".", maxsplit=1)[0]
            locs = "".join(
                f"<url><loc>https://big.example/products/{n}-{i}</loc></url>" for i in range(5)
            )
            return f"<urlset>{locs}</urlset>"
        raise Reject("not found")

    pages = shops_b3._collected(fetch, "big.example")
    sitemaps = [u for u in fetched if u.endswith(".xml") and "sitemap-" in u]
    assert len(set(fetched) - {"https://big.example/robots.txt"}) <= shops_b3.SITEMAP_FILES
    assert sitemaps and all("products" in u for u in sitemaps)
    assert pages and all("/products/" in u for u in pages)


def test_a_rate_limited_sitemap_is_skipped_like_a_refusal() -> None:
    def fetch(url: str) -> str:
        if url.endswith("/sitemap.xml"):
            raise TooManyRequests("HTTP 429; pause before resuming the same draw")
        if url.endswith("/sitemap.xml.gz"):
            locs = "".join(
                f"<url><loc>https://shop.example/products/{i}</loc></url>" for i in range(3)
            )
            return f"<urlset>{locs}</urlset>"
        raise Reject("not found")

    assert shops_b3._collected(fetch, "shop.example") == [
        f"https://shop.example/products/{i}" for i in range(3)
    ]


def test_a_retailer_is_left_after_its_tries_even_without_a_keep() -> None:
    rows = [f"Shop {i},shop-{i}.example,x" for i in range(20)]
    text = "Retailer,Domain\n" + "\n".join(rows)

    def fetch(url: str) -> str:
        if not url.endswith("/sitemap.xml"):
            raise Reject("product sitemap refused")
        host = urlsplit(url).hostname
        locs = "".join(f"<url><loc>https://{host}/products/{i}</loc></url>" for i in range(20))
        return f"<urlset>{locs}</urlset>"

    found = shop_candidates(
        fetch,
        text,
        "# none\n",
        lambda _host: False,
        random.Random(0),
        ShopRun(kept={"n": 0}, per_retailer=1, tries_per_retailer=4),
    )
    hosts = [urlsplit(next(found).url).hostname for _ in range(8)]
    assert len(set(hosts[:4])) == 1 and len(set(hosts[4:])) == 1 and hosts[0] != hosts[4]


def test_a_journaled_retailer_keeps_its_own_cap() -> None:
    rows = [f"Shop {i},shop-{i}.example,x" for i in range(20)]
    text = "Retailer,Domain\n" + "\n".join(rows)

    def fetch(url: str) -> str:
        if not url.endswith("/sitemap.xml"):
            raise Reject("product sitemap refused")
        host = urlsplit(url).hostname
        locs = "".join(f"<url><loc>https://{host}/products/{i}</loc></url>" for i in range(20))
        return f"<urlset>{locs}</urlset>"

    def hosts(by_host: dict[str, int]) -> list[str]:
        found = shop_candidates(
            fetch,
            text,
            "# none\n",
            lambda _host: False,
            random.Random(0),
            ShopRun(kept={"n": 0}, per_retailer=1, tries_per_retailer=4, tries_by_host=by_host),
        )
        return [urlsplit(next(found).url).hostname or "" for _ in range(10)]

    first = hosts({})[0]
    seen = hosts({first: 6})
    assert seen[:6] == [first] * 6 and seen[6] != first and len(set(seen[6:10])) == 1


def _twenty_shops() -> tuple[str, Callable[[str], str]]:
    rows = [f"Shop {i},shop-{i}.example,x" for i in range(20)]
    text = "Retailer,Domain\n" + "\n".join(rows)

    def fetch(url: str) -> str:
        if not url.endswith("/sitemap.xml"):
            raise Reject("product sitemap refused")
        host = urlsplit(url).hostname
        locs = "".join(f"<url><loc>https://{host}/products/{i}</loc></url>" for i in range(20))
        return f"<urlset>{locs}</urlset>"

    return text, fetch


def _hosts(run: ShopRun, n: int, keep_on: frozenset[int] = frozenset()) -> list[str]:
    text, fetch = _twenty_shops()
    found = shop_candidates(fetch, text, "# none\n", lambda _h: False, random.Random(0), run)
    seen = []
    for i in range(n):
        seen.append(urlsplit(next(found).url).hostname or "")
        if i in keep_on:
            assert run.kept is not None
            run.kept["n"] += 1
    return seen


def test_a_new_retailer_with_no_keep_in_three_tries_is_left() -> None:
    seen = _hosts(ShopRun(kept={"n": 0}, per_retailer=3, tries_per_retailer=12, early_leave=3), 9)
    assert [len(set(seen[i : i + 3])) for i in (0, 3, 6)] == [1, 1, 1]
    assert len(set(seen)) == 3


def test_a_retailer_that_keeps_early_takes_its_full_tries() -> None:
    run = ShopRun(kept={"n": 0}, per_retailer=3, tries_per_retailer=12, early_leave=3)
    seen = _hosts(run, 6, keep_on=frozenset({1}))
    assert len(set(seen[:6])) == 1


def test_retailers_already_in_the_journal_replay_under_their_old_cap() -> None:
    old = _hosts(ShopRun(kept={"n": 0}, per_retailer=3, tries_per_retailer=12), 30)
    run = ShopRun(
        kept={"n": 0}, per_retailer=3, tries_per_retailer=12, early_leave=3, early_after=13
    )
    new = _hosts(run, 30)
    # The first 12 tries are one retailer under the old cap; the 13th starts a journaled
    # retailer before the cut, which also keeps 12. The next retailer is new and takes 3.
    assert new[:24] == old[:24]
    assert len(set(new[24:27])) == 1 and new[27] != new[24]
