import json

from tests.support.shop_page import reading

END = "*Place facts from this page's own structured data"


def ld(*items: object) -> str:
    return "".join(f'<script type="application/ld+json">{json.dumps(i)}</script>' for i in items)


def page(head: str, body: str) -> str:
    return f"<html><head><title>Example place</title>{head}</head><body>{body}</body></html>"


def facts(html: str) -> str:
    markdown = reading(html).markdown
    return markdown.partition(END)[0] if END in markdown else ""


def store(name: str = "") -> str:
    """A warehouse whose departments' hours and phones sit beside, not inside, their scopes."""
    named = f'<span itemprop="name">{name}</span>' if name else ""
    panel = (
        '<div class="panel"><a class="accordion"><span itemprop="department" itemscope '
        'itemtype="https://schema.org/{kind}"><span itemprop="name">{dept}</span></span></a>'
        "<div>{props}</div></div>"
    )
    tires = "".join(
        f'<time itemprop="openingHours" datetime="{t}">{t}</time>'
        for t in ("Mon-Fri. 9:00am - 8:30pm", "Sat. 9:30am - 7:00pm", "Sun. 9:00am - 7:00pm")
    )
    pharmacy = "".join(
        f'<time itemprop="openingHours" datetime="{t}">{t}</time>'
        for t in ("Mon-Fri. 9:00am - 7:00pm", "Sat. 9:00am - 6:00pm", "Sun. CLOSED")
    )
    own = "".join(
        f'<time itemprop="openingHours" datetime="{d} ">{t}</time>'
        for d, t in (
            ("Su", "Mon-Fri. 09:00AM - 08:30PM"),
            ("Sa", "Sat. 09:00AM - 07:00PM"),
            ("Su", "Sun. 09:00AM - 07:00PM"),
            ("Su", "Mon-Fri. 10:00AM - 08:30PM"),
            ("Sa", "Sat. 09:30AM - 07:00PM"),
            ("Su", "Sun. 10:00AM - 07:00PM"),
        )
    )
    body = (
        '<main itemscope itemtype="http://schema.org/Store">'
        f"<h1>Warehouse 7</h1>{named}"
        '<div itemprop="location" itemscope itemtype="http://schema.org/PostalAddress">'
        '<span itemprop="streetAddress">12 Example Rd</span>, '
        '<span itemprop="addressLocality">Springfield</span> '
        '<span itemprop="telephone">(555) 010-0100</span></div>'
        f"{own}"
        + panel.format(
            kind="AutomotiveBusiness",
            dept="Tire Service Center",
            props=tires + '<span itemprop="telephone">(555) 010-0101</span>',
        )
        + panel.format(
            kind="Pharmacy",
            dept="Pharmacy",
            props='<span itemprop="telephone">(555) 010-0102</span>' + pharmacy,
        )
        + "<p>Shop our warehouse for groceries and more.</p></main>"
    )
    return page("", body)


def test_a_place_without_a_real_name_gets_no_block() -> None:
    assert facts(store()) == ""
    nameless = {"@type": "Store", "name": "Store", "telephone": "(555) 010-0100"}
    assert facts(page(ld(nameless), "<main><p>Open daily.</p></main>")) == ""
    no_contact = {"@type": "Store", "name": "Corner Shop", "openingHours": "Mo-Fr 09:00-17:00"}
    assert facts(page(ld(no_contact), "<main><p>Open daily.</p></main>")) == ""


def test_departments_keep_their_own_hours_and_two_schedules_are_not_merged() -> None:
    block = facts(store("Warehouse 7"))
    assert block.startswith("**Place** Warehouse 7 (Store)")
    assert "- **Address** 12 Example Rd, Springfield" in block
    assert "- **Phone** (555) 010-0100" in block
    assert "- **Hours** Mon-Fri 9:00-20:30 · Sat-Sun 9:00-19:00" in block
    assert (
        "- **Hours, second list** Mon-Fri 10:00-20:30 · Sat 9:30-19:00 · Sun 10:00-19:00" in block
    )
    assert (
        "- **Tire Service Center** (555) 010-0101 · Mon-Fri 9:00-20:30 · Sat 9:30-19:00 · "
        "Sun 9:00-19:00"
    ) in block
    assert (
        "- **Pharmacy** (555) 010-0102 · Mon-Fri 9:00-19:00 · Sat 9:00-18:00 · Sun closed" in block
    )
    assert "Su;" not in block and "010-0101" not in block.split("- **Tire")[0]


def test_hours_that_cannot_be_read_are_shown_as_written_on_their_own_line() -> None:
    shop = {
        "@type": "Bakery",
        "name": "Corner Bakery",
        "telephone": "(555) 010-0110",
        "openingHours": ["Mo-Fr 07:00-15:00", "Call ahead on holidays"],
    }
    block = facts(page(ld(shop), "<main><p>Bread every morning.</p></main>"))
    assert "- **Hours** Mon-Fri 7:00-15:00\n" in block
    assert "- **Hours as written** Call ahead on holidays" in block


def test_closures_and_holiday_hours_come_before_the_regular_week() -> None:
    library = {
        "@type": "Library",
        "name": "Central Library",
        "telephone": "(555) 010-0120",
        "openingHours": "Mo-Su 10:00-18:00",
        "specialOpeningHoursSpecification": {
            "validFrom": "2026-12-25",
            "validThrough": "2026-12-25",
            "opens": "00:00",
            "closes": "00:00",
        },
    }
    body = (
        "<main><h1>Central Library</h1><h2>Hours</h2><h3>Today's Hours</h3>"
        "<p>Today: Thanksgiving Holidays</p><p>Closed until 8:00am Saturday</p>"
        "<h3>Regular Hours</h3><p>Monday</p><p>10:00AM - 6:00PM</p>"
        "<p><b>Thanksgiving Day:</b></p><p>Closed</p>"
        "<h3>Upcoming Holidays and Closures</h3><p>Thanksgiving Holidays</p>"
        "<p>Thursday, November 26, 2026 - Friday, November 27, 2026</p><p>Closed All Day</p>"
        "<h2>News</h2><p>Our Thanksgiving book drive closed with 300 donations.</p></main>"
    )
    block = facts(page(ld(library), body))
    lines = block.splitlines()
    special = next(i for i, line in enumerate(lines) if "Special hours" in line)
    assert special < next(i for i, line in enumerate(lines) if line.startswith("- **Hours**"))
    assert "- **Special hours** 2026-12-25 closed" in block
    for said in (
        "Today: Thanksgiving Holidays · Closed until 8:00am Saturday",
        "Thanksgiving Day: Closed",
        "Thanksgiving Holidays · Thursday, November 26, 2026 - Friday, November 27, 2026 · "
        "Closed All Day",
    ):
        assert said in block
    assert "book drive" not in block


def test_hours_and_phone_from_the_page_text_when_the_data_has_none() -> None:
    restaurant = {"@type": "LocalBusiness", "name": "Quail House", "address": "1 Bird St"}
    body = (
        "<main><h1>Quail House</h1><p>Reservations open 30 days ahead.</p></main>"
        "<footer><h4>HOURS</h4><p>Sun-Thurs: 5:30 pm - 10:00 pm<br>Fri-Sat: 5:30 pm - 10:30 pm</p>"
        "<h4>UPCOMING CLOSURES</h4><p>November 21, 26<br>December 24-25</p>"
        '<p><a href="tel:5550100130">(555) 010-0130</a></p></footer>'
    )
    block = facts(page(ld(restaurant), body))
    assert (
        "- **Hours, as the page's text writes them** Sun-Thurs: 5:30 pm - 10:00 pm · "
        "Fri-Sat: 5:30 pm - 10:30 pm"
    ) in block
    assert "UPCOMING CLOSURES: November 21, 26 · December 24-25" in block
    assert "- **Phone, from the page's link** (555) 010-0130" in block


def test_a_rating_is_shown_only_as_the_data_states_it() -> None:
    reviews = [
        {
            "@type": "Review",
            "author": {"@type": "Organization", "name": site},
            "reviewRating": {"ratingValue": value},
        }
        for site, value in (("Google", 5), ("Yelp", 4.9))
    ]
    plumber = {
        "@type": "Plumber",
        "name": "Thumbs Plumbing",
        "telephone": "(555) 010-0140",
        "aggregateRating": {"ratingValue": 4.91, "reviewCount": 260},
        "review": [
            *reviews,
            {
                "@type": "Review",
                "author": {"@type": "Person", "name": "A. Person"},
                "reviewRating": {"ratingValue": 1},
            },
        ],
    }
    per_site = "<main><h2>Review Sources</h2><p><b>Yelp</b></p><p>4.9(238)</p></main>"
    block = facts(page(ld(plumber), per_site))
    assert "4.91" not in block and "260" not in block
    assert "- **Ratings by source** Google 5 · Yelp 4.9 (from the page's own data)" in block
    assert "A. Person" not in block
    sourced = {
        **plumber,
        "aggregateRating": {"ratingValue": 4.8, "reviewCount": 314, "author": {"name": "Google"}},
    }
    assert "- **Rating** 4.8 · 314 reviews (Google, from the page's own data)" in facts(
        page(ld(sourced), per_site)
    )
    plain = {**plumber, "review": []}
    assert "- **Rating** 4.91 · 260 reviews (from the page's own data)" in facts(
        page(ld(plain), "<main><p>Licensed plumbers since 2009.</p></main>")
    )


def test_a_closed_business_says_so_first() -> None:
    ramen = {"@type": "Restaurant", "name": "Noodle Bar", "telephone": "(555) 010-0150"}
    block = facts(page(ld(ramen), "<main><h1>Noodle Bar</h1><p>TEMPORARILY CLOSED</p></main>"))
    assert block.splitlines()[1] == "- **Status, as the page says** TEMPORARILY CLOSED"
