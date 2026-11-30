import json

from tests.support.shop_page import URL, reading

FACTS_END = "*Place facts from this page's own structured data"


def page(*data: object, body: str = "<p>Visit our branch downtown.</p>", head: str = "") -> str:
    scripts = "".join(
        f'<script type="application/ld+json">{json.dumps(item)}</script>' for item in data
    )
    return (
        f"<html><head><title>King Library</title>{head}{scripts}</head>"
        f"<body><main><h1>King Library</h1>{body}</main></body></html>"
    )


def day(name: str, opens: str, closes: str) -> dict[str, str]:
    return {
        "@type": "OpeningHoursSpecification",
        "dayOfWeek": f"https://schema.org/{name}",
        "opens": opens,
        "closes": closes,
    }


LIBRARY = {
    "@context": "https://schema.org",
    "@type": "Library",
    "name": "King Library",
    "url": URL,
    "telephone": "+1-408-555-0142",
    "address": {
        "@type": "PostalAddress",
        "streetAddress": "150  E San Fernando St",
        "addressLocality": "San Jose",
        "addressRegion": "California",
        "postalCode": "95112",
        "addressCountry": "US",
    },
    "geo": {"@type": "GeoCoordinates", "latitude": 37.3356906, "longitude": -121.88525579999998},
    "openingHoursSpecification": [
        *(day(d, "08:00:00", "20:00:00") for d in ("Monday", "Tuesday", "Wednesday", "Thursday")),
        day("Friday", "08:00:00", "18:00:00"),
        day("Saturday", "08:00:00", "18:00:00"),
        day("Sunday", "13:00:00", "18:00:00"),
    ],
}


def test_a_library_page_opens_with_its_own_facts_and_keeps_its_text() -> None:
    doc = reading(page(LIBRARY))
    facts, end, body = doc.markdown.partition(FACTS_END)
    assert end and doc.markdown.startswith("**Place** King Library (Library)\n")
    assert "- **Address** 150 E San Fernando St, San Jose, California 95112, US" in facts
    assert "- **Phone** +1-408-555-0142" in facts
    assert "- **Hours** Mon-Thu 8:00-20:00 · Fri-Sat 8:00-18:00 · Sun 13:00-18:00" in facts
    assert "- **Coordinates** 37.3356906, -121.8852558" in facts
    # The weekday comes from the capture's own time, never from the clock.
    weekday = doc.fetched_at.strftime("%A, %Y-%m-%d")
    assert f"- **Read by hearth on** {weekday} (UTC)" in facts
    assert "Visit our branch downtown." in body
    assert doc.meta["place_source"] == "JSON-LD"


def test_hours_text_ratings_special_days_and_price_range_are_stated_as_given() -> None:
    restaurant = {
        "@type": ["Restaurant", "LocalBusiness"],
        "name": "Ramen House",
        "telephone": "(206) 555-0100",
        "address": "1222 E Pine St, Seattle, WA 98122",
        "openingHours": ["Mo-Th 11:00-21:30", "Fr,Sa 11:00-22:00", "Su 12:00-21:00"],
        "specialOpeningHoursSpecification": [
            {"validFrom": d, "validThrough": d, "opens": opens, "closes": closes}
            for d, opens, closes in (
                ("2026-11-26", "00:00", "00:00"),
                ("2026-12-24", "11:00", "15:00"),
            )
        ],
        "aggregateRating": {"ratingValue": "4.4", "bestRating": "5", "reviewCount": "6372"},
        "priceRange": "$$",
    }
    facts = reading(page(restaurant)).markdown.partition(FACTS_END)[0]
    assert facts.startswith("**Place** Ramen House (Restaurant)")
    assert "- **Hours** Mon-Thu 11:00-21:30 · Fri-Sat 11:00-22:00 · Sun 12:00-21:00" in facts
    assert "- **Special hours** 2026-11-26 closed · 2026-12-24 11:00-15:00" in facts
    assert "- **Rating** 4.4 out of 5 · 6372 reviews" in facts
    assert "- **Price range** $$" in facts
    assert "- **Address** 1222 E Pine St, Seattle, WA 98122" in facts


def test_microdata_and_departments_with_their_own_hours() -> None:
    html = """<main itemscope itemtype="https://schema.org/Dentist">
      <h1 itemprop="name">Bright Smiles</h1><span itemprop="telephone">(503) 555-0142</span>
      <div itemprop="address" itemscope itemtype="https://schema.org/PostalAddress">
      <span itemprop="streetAddress">410 SE Ash St</span>,
      <span itemprop="addressLocality">Portland</span></div>
      <meta itemprop="openingHours" content="Mo-Fr 09:00-17:00">
      <p>We see new patients.</p></main>"""
    facts = reading(html).markdown.partition(FACTS_END)[0]
    assert facts.startswith("**Place** Bright Smiles (Dentist)")
    assert "- **Hours** Mon-Fri 9:00-17:00" in facts and "410 SE Ash St, Portland" in facts
    store = {
        "@type": "LocalBusiness",
        "name": "Warehouse 143",
        "telephone": "(650) 555-1841",
        "department": [
            {
                "@type": "Pharmacy",
                "name": "Pharmacy",
                "telephone": "(650) 555-7160",
                "openingHoursSpecification": [
                    {
                        "dayOfWeek": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
                        "opens": "09:00:00",
                        "closes": "19:00:00",
                    },
                    {"dayOfWeek": ["Sunday"], "opens": "00:00:00", "closes": "00:00:00"},
                ],
            },
            {"@type": "Optician", "name": "Optical"},
        ],
    }
    facts = reading(page(store)).markdown.partition(FACTS_END)[0]
    assert "- **Pharmacy** (650) 555-7160 · Mon-Fri 9:00-19:00 · Sun closed" in facts
    assert "Optical" not in facts


def test_a_chain_city_page_gives_five_places_and_a_count() -> None:
    stores = [
        {"@type": "Store", "name": f"Store {n}", "telephone": f"(303) 555-01{n:02d}"}
        for n in range(1, 8)
    ]
    facts = reading(page({"@graph": stores})).markdown.partition(FACTS_END)[0]
    assert facts.count("**Place** ") == 5 and "Store 5" in facts and "Store 6" not in facts
    assert "7 places on this page; the first 5 are shown." in facts


def test_product_and_article_pages_and_bare_names_get_no_place_facts() -> None:
    shop = {"@type": "Store", "name": "Lamp Shop", "telephone": "(303) 555-0100"}
    product = {"@type": "Product", "name": "King Library", "offers": {"price": "12.00"}}
    assert "**Place**" not in reading(page(shop, product)).markdown
    post = {"@type": "BlogPosting", "headline": "Our new hours"}
    assert "**Place**" not in reading(page(shop, post)).markdown
    assert "**Place**" not in reading(page({"@type": "Store", "name": "Only a name"})).markdown
