"""Shop rows are a seeded 10-and-10 draw, then a specification question and a price."""

from __future__ import annotations

import random

import pytest
from evals.capability.network import PoolError, Reject
from evals.capability.shops_b3 import (
    BILLIONS_CSV,
    PageView,
    SpecRow,
    choose,
    draw_retailers,
    parse_retailers,
    product_urls,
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
    rows = [f"Shop {i},shop-{i}.example,Accessible" for i in range(12)] + [
        f"Other {i},other-{i}.example,Blocked" for i in range(12)
    ]
    text = "Retailer,Domain,Classification\n" + "\n".join(rows)
    retailers = parse_retailers(text)
    known = frozenset(f"shop-{i}.example" for i in range(12))
    drawn = draw_retailers(
        retailers, known, blocked=lambda host: host == "shop-0.example", rng=random.Random(1)
    )
    assert len(drawn) == 20
    assert sum(item.host in known for item in drawn) == 10
    assert all(item.host != "shop-0.example" for item in drawn)


def test_a_short_shop_stratum_stops_the_draw() -> None:
    retailers = parse_retailers(CSV)
    with pytest.raises(PoolError, match="shop stratum short"):
        draw_retailers(
            retailers,
            frozenset({"alpha.example"}),
            blocked=lambda _host: False,
            rng=random.Random(0),
        )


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


def test_shop_hosts_match_without_www() -> None:
    text = 'hosts = ["www.alpha.example", "beta.example"]\n'
    assert shop_hosts(text) == frozenset({"alpha.example", "beta.example"})
