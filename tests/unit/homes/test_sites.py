"""Each site's row parse on a small synthetic page shaped like the site's own data."""

from decimal import Decimal

from tests.unit.homes.fixtures import fields, ld, next_data, page, query, snapshot, target

from hearth.offers.homes.sites import hotpads, mlslistings, redfin, rentcom, trulia, zillow, zumper

_ZILLOW = "https://www.zillow.com/fernbrook-yards-chicago-il/rentals/"


def _zillow_state(*items: dict[str, object]) -> dict[str, object]:
    search = {"listResults": list(items), "mapResults": []}
    listing = {"totalResultCount": 154, "pagination": {"nextUrl": "/x/rentals/2_p/"}}
    return {
        "props": {
            "pageProps": {
                "searchPageState": {"cat1": {"searchResults": search, "searchList": listing}}
            }
        }
    }


def test_zillow_unit_and_building_rows_say_which_price_is_which() -> None:
    unit = {
        "zpid": "1",
        "statusType": "FOR_RENT",
        "isBuilding": False,
        "relaxed": False,
        "detailUrl": "https://www.zillow.com/homedetails/260-Kip-St-UNIT-503/1_zpid/",
        "addressStreet": "260 Kip St Unit 503",
        "addressCity": "Chicago",
        "addressState": "IL",
        "addressZipcode": "60657",
        "unformattedPrice": 6500,
        "beds": 2,
        "baths": 2,
        "area": 1145,
        "hdpData": {"homeInfo": {"daysOnZillow": 1, "homeType": "APARTMENT"}},
        "listCardRecommendation": {"ctaRecommendations": [{"displayString": "312-555-0100"}]},
    }
    building = {
        "lotId": 9,
        "statusType": "FOR_RENT",
        "isBuilding": True,
        "relaxed": True,
        "detailUrl": "/apartments/chicago-il/wren/Demo01/",
        "address": "1200 Zed St, Chicago, IL",
        "addressStreet": "1200 Zed St # 1-337",
        "addressCity": "Chicago",
        "addressState": "IL",
        "addressZipcode": "60614",
        "buildingName": "Wren",
        "units": [{"price": "$3,739+", "beds": "0"}, {"price": "$5,759+", "beds": "2"}],
    }
    q = query(destination="Fernbrook Yards, Chicago, IL", beds=(2, 2))
    got = zillow.parse(
        q,
        target("zillow", _ZILLOW),
        page(_ZILLOW),
        snapshot(_ZILLOW, next_data(_zillow_state(unit, building))),
    )
    first, second = (fields(row) for row in got.rows)
    assert first["unit"] == "503" and first["price_basis"] == "unit" and first["sqft"] == 1145
    assert first["days_on_site"] == 1 and first["in_area"] is True
    # The building's starting price for the asked 2 bedrooms, not its studio price.
    assert second["rent_usd"] == Decimal(5759) and second["price_basis"] == "from"
    assert "unit" not in second and second["building"] == "Wren" and second["in_area"] is False
    assert got.total == 154 and got.next_url == "https://www.zillow.com/x/rentals/2_p/"
    assert not [c for row in got.rows for c in row.claims if "555" in str(c.value)]


def test_zillow_sold_rows_carry_the_sold_date() -> None:
    sold = {
        "zpid": "7",
        "statusType": "SOLD",
        "detailUrl": "https://www.zillow.com/homedetails/x/7_zpid/",
        "addressStreet": "175 Brackett St Unit 206",
        "addressZipcode": "60657",
        "unformattedPrice": 780000,
        "beds": 2,
        "baths": 2,
        "area": 1068,
        "hdpData": {"homeInfo": {"dateSold": 1795420800000}},
    }
    url = "https://www.zillow.com/chicago-il-60657/sold/"
    got = zillow.parse(
        query("sale", state="sold"),
        target("zillow", url),
        page(url),
        snapshot(url, next_data(_zillow_state(sold))),
    )
    assert fields(got.rows[0])["sold_on"] == "2026-11-23"
    assert fields(got.rows[0])["sold_usd"] == Decimal(780000)


_REDFIN = "https://www.redfin.com/zipcode/60614/apartments-for-rent"
_HOLLIS = "https://www.redfin.com/IL/Chicago/Hollis/apartment/2"
_ASHGROVE = "https://www.redfin.com/IL/Chicago/Ashgrove/apartment/1"
_CARDS = f"""168 rentals

- [Hollis | 3206 Brackett Ave E, Chicago, IL 60614]({_HOLLIS})

  $1,595+/mo

  1 bed1-1.5 bath451-666 sq ft

  3 units match • Laundry in unit

  (312) 555-0100
- [Ashgrove | 703 Tamsin Ave E, Chicago, IL 60614]({_ASHGROVE})

  $2,495/mo

  1 bed1 bath670 sq ft

  1 unit match • Pets welcome
"""


def _redfin_home(url: str, street: str, rooms: str, price: str) -> list[dict[str, object]]:
    home = {
        "@type": "Accommodation",
        "name": f"Name - {street}",
        "url": url,
        "address": {
            "streetAddress": street,
            "addressLocality": "Chicago",
            "addressRegion": "IL",
            "postalCode": "60614",
        },
        "numberOfRooms": rooms,
        "floorSize": {"value": "451"},
    }
    return [
        home,
        {"@type": "Product", "offers": {"price": price, "priceCurrency": "USD"}, "url": url},
    ]


def test_redfin_reads_json_ld_and_takes_baths_and_basis_from_the_card() -> None:
    snap = snapshot(
        _REDFIN,
        ld(_redfin_home(_HOLLIS, "3206 Brackett Ave E", "1", "1595")),
        ld(_redfin_home(_ASHGROVE, "703 Tamsin Ave E", "1", "2495")),
    )
    got = redfin.parse(
        query(destination="60614"), target("redfin", _REDFIN), page(_REDFIN, _CARDS), snap
    )
    hollis, ashgrove = (fields(row) for row in got.rows)
    assert hollis["price_basis"] == "from" and hollis["baths_high"] == Decimal("1.5")
    assert (hollis["sqft"], hollis["sqft_high"]) == (451, 666)
    assert ashgrove["price_basis"] == "unit" and ashgrove["baths"] == 1 and ashgrove["sqft"] == 670
    assert got.total == 168 and got.next_url == _REDFIN + "/page-2"
    assert not [c for row in got.rows for c in row.claims if "555-0100" in str(c.value)]


def test_redfin_sold_needs_the_card_date() -> None:
    url = "https://www.redfin.com/IL/Chicago/603-Wexmoor-St-60657/home/88003001"
    home = {
        "@type": "SingleFamilyResidence",
        "url": url,
        "numberOfRooms": 2,
        "address": {"streetAddress": "603 Wexmoor St", "postalCode": "60657"},
    }
    cards = (
        f"- [603 Wexmoor St]({url})\n\n  SOLD SEP 16, 2026\n\n"
        "  $1,200,000 Last sold price\n\n  2 beds2 baths1,050 sq ft\n"
    )
    search = "https://www.redfin.com/zipcode/60657"
    got = redfin.parse(
        query("sale", "60657", state="sold"),
        target("redfin", search),
        page(search, cards),
        snapshot(search, ld(home)),
    )
    row = fields(got.rows[0])
    assert row["sold_on"] == "2026-09-16" and row["sold_usd"] == Decimal(1200000)


def test_zumper_state_keeps_amenities_and_drops_contacts() -> None:
    item = {
        "listing_id": 5,
        "building_id": 7,
        "url": "/apartment-buildings/p1/wren-fernbrook-yards-chicago-il",
        "address": "1200 Zed St",
        "city": "Chicago",
        "state": "IL",
        "zipcode": "60614",
        "neighborhood_name": "Fernbrook Yards",
        "building_name": "Wren",
        "min_price": 5759,
        "max_price": 6597,
        "min_bedrooms": 2,
        "max_bedrooms": 2,
        "min_bathrooms": 2,
        "max_bathrooms": 2,
        "min_square_feet": 1070,
        "max_square_feet": 9223372036854775807,
        "amenity_tags": ["In-Unit Laundry"],
        "agent_name": "A Person",
        "phone": "(312) 555-0100",
        "short_description": "Call A Person at 312-555-0100",
        "listed_on": 1795130516,
    }
    state = (
        "window.__PRELOADED_STATE__ = "
        + __import__("json").dumps(
            {"currentSearch": {"listables": {"listables": [item], "matching": 25}}}
        )
        + ";"
    )
    url = "https://www.zumper.com/apartments-for-rent/chicago-il/fernbrook-yards"
    got = zumper.parse(
        query(destination="Fernbrook Yards, Chicago, IL"),
        target("zumper", url),
        page(url),
        snapshot(url, ({}, state)),
    )
    row = got.rows[0]
    assert fields(row)["price_basis"] == "from" and fields(row)["in_area"] is True
    assert fields(row)["sqft"] == 1070 and "sqft_high" not in fields(row)
    assert [c.value for c in row.claims if c.field == "feature"] == ["In-Unit Laundry"]
    assert not any("Person" in str(c.value) or "555" in str(c.value) for c in row.claims)


def test_trulia_building_and_room_rows() -> None:
    homes = [
        {
            "url": "/building/wren-1200-zed-st-1",
            "typedHomeId": "1_BUILDING_ID",
            "location": {
                "streetAddress": "1200 Zed St",
                "city": "Chicago",
                "stateCode": "IL",
                "zipCode": "60614",
            },
            "price": {"__typename": "HOME_PriceRange", "min": 5759, "max": 6127},
            "bedrooms": {"min": 2, "max": 2},
            "floorSpace": {"formattedDimension": "1,070-1,138 sqft"},
            "metadata": {"unifiedListingType": "RENTAL_COMMUNITY"},
        },
        {
            "url": "/home/110-tamsin-st-309",
            "location": {"streetAddress": "110 Tamsin St #309"},
            "price": {"price": 3500},
            "metadata": {"unifiedListingType": "RENTAL_R4R"},
        },
    ]
    url = "https://www.trulia.com/for_rent/60614_zip/"
    data = {"props": {"searchData": {"homes": homes, "totalHomes": 2}}}
    got = trulia.parse(query(), target("trulia", url), page(url), snapshot(url, next_data(data)))
    assert len(got.rows) == 1  # a room for rent is not a home
    row = fields(got.rows[0])
    assert row["price_basis"] == "from" and row["price_high_usd"] == Decimal(6127)
    assert (row["sqft"], row["sqft_high"]) == (1070, 1138)


def test_hotpads_building_price_spans_every_unit_size() -> None:
    url = "https://hotpads.com/fernbrook-yards-chicago-il/apartments-for-rent"
    item = {
        "@type": "ApartmentComplex",
        "url": "https://hotpads.com/wren-chicago-il-60614-demo02/pad",
        "name": "Wren",
        "address": {"streetAddress": "1200 Zed St", "postalCode": "60614"},
        "offers": {"@type": "AggregateOffer", "lowPrice": 3739, "highPrice": 7597},
    }
    graph = {
        "@graph": [{"@type": "ItemList", "numberOfItems": 1, "itemListElement": [{"item": item}]}]
    }
    cards = f"- [Wren]({item['url']})\n\n  $3,739+ /mo\n\n  Studio - 2 beds · 23 units available\n"
    got = hotpads.parse(query(), target("hotpads", url), page(url, cards), snapshot(url, ld(graph)))
    row = fields(got.rows[0])
    assert (row["beds"], row["beds_high"]) == (0, 2) and row["price_scope"] == "all unit sizes"


def test_rentcom_uses_the_filter_match_and_the_page_neighbourhood() -> None:
    listing = {
        "id": "lc1",
        "name": "Juniper",
        "address": "690 Larch Row",
        "urlPathname": "/apartment/juniper-lc1",
        "location": {"city": "Chicago", "stateAbbr": "IL", "zip": "60614"},
        "hoodIds": [88003002],
        "priceText": "$4,550+",
        "amenitiesHighlighted": ["Washer & Dryer In Unit"],
    }
    match = {
        "listingId": "lc1",
        "prices": {"low": 6241, "high": 6413},
        "beds": {"low": 2, "high": 2},
        "totalAvailable": 2,
        "sqFtRange": {"min": 1004, "max": 1048},
    }
    data = {
        "props": {
            "pageProps": {
                "pageData": {
                    "location": {
                        "type": "hood",
                        "shapeId": "88003002",
                        "listingSearch": {
                            "total": 1,
                            "listings": [listing],
                            "filterMatchResults": [match],
                        },
                    }
                }
            }
        }
    }
    url = "https://www.rent.com/illinois/chicago-apartments/fernbrook-yards-neighborhood"
    got = rentcom.parse(
        query(destination="Fernbrook Yards, Chicago, IL"),
        target("rentcom", url),
        page(url),
        snapshot(url, next_data(data)),
    )
    row = fields(got.rows[0])
    assert row["rent_usd"] == Decimal(6241) and row["price_basis"] == "from"
    assert row["in_area"] is True and row["beds"] == 2


def test_mlslistings_sold_cards_keep_the_date_and_drop_the_agent() -> None:
    url = "https://www.mlslistings.com/search/result/zip/60657/recentlySold"
    home = "https://www.mlslistings.com/property/ml1/175-brackett-st-206-chicago-il-60657/17"
    cards = (
        "#### 60657 Recently Sold Real Estate \\& Homes: 92 Results\n\n"
        f"- [175 Brackett St #206, Chicago, IL 60657]({home})\n\n"
        "  ###### **$780,000**Sold on Nov 23, 2026\n\n  Condominium\n\n"
        "  MLS #:**ML1****2**Bd**2**Ba**1,068**Sq Ft\n\n  **0.71**Acres Lot**1**Garage\n\n"
        "  Agent:**A Person**Phone:**(312) 555-0100**\n"
    )
    got = mlslistings.parse(
        query("sale", "60657", state="sold"),
        target("mlslistings", url),
        page(url, cards),
        snapshot(url),
    )
    row = fields(got.rows[0])
    assert (row["sold_on"], row["sold_usd"], row["sqft"]) == ("2026-11-23", Decimal(780000), 1068)
    assert row["unit"] == "206" and row["home_type"] == "condominium" and got.total == 92
    assert not [c for c in got.rows[0].claims if "Person" in str(c.value) or "555" in str(c.value)]
