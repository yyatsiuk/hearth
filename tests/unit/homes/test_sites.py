"""Each site's row parse on a small synthetic page shaped like the site's own data."""

from decimal import Decimal

from tests.unit.homes.fixtures import fields, ld, next_data, page, query, snapshot, target

from hearth.homes.sites import hotpads, mlslistings, redfin, rentcom, trulia, zillow, zumper

_ZILLOW = "https://www.zillow.com/mission-bay-san-francisco-ca/rentals/"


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
        "detailUrl": "https://www.zillow.com/homedetails/260-King-St-UNIT-503/1_zpid/",
        "addressStreet": "100 Example St Unit 503",
        "addressCity": "San Francisco",
        "addressState": "CA",
        "addressZipcode": "00000",
        "unformattedPrice": 6500,
        "beds": 2,
        "baths": 2,
        "area": 1145,
        "hdpData": {"homeInfo": {"daysOnZillow": 1, "homeType": "APARTMENT"}},
        "listCardRecommendation": {"ctaRecommendations": [{"displayString": "415-555-0100"}]},
    }
    building = {
        "lotId": 9,
        "statusType": "FOR_RENT",
        "isBuilding": True,
        "relaxed": True,
        "detailUrl": "/apartments/san-francisco-ca/mb360/5XjSnF/",
        "address": "100 Example St, San Francisco, CA",
        "addressStreet": "100 Example St # 1-337",
        "addressCity": "San Francisco",
        "addressState": "CA",
        "addressZipcode": "00000",
        "buildingName": "Example Building",
        "units": [{"price": "$3,739+", "beds": "0"}, {"price": "$5,759+", "beds": "2"}],
    }
    q = query(destination="Example District, San Francisco, CA", beds=(2, 2))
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
    assert "unit" not in second and second["building"] == "Example Building" and second["in_area"] is False
    assert got.total == 154 and got.next_url == "https://www.zillow.com/x/rentals/2_p/"
    assert not [c for row in got.rows for c in row.claims if "555" in str(c.value)]


def test_zillow_sold_rows_carry_the_sold_date() -> None:
    sold = {
        "zpid": "7",
        "statusType": "SOLD",
        "detailUrl": "https://www.zillow.com/homedetails/x/7_zpid/",
        "addressStreet": "100 Example St Unit 206",
        "addressZipcode": "00000",
        "unformattedPrice": 780000,
        "beds": 2,
        "baths": 2,
        "area": 1068,
        "hdpData": {"homeInfo": {"dateSold": 1795420800000}},
    }
    url = "https://www.zillow.com/san-francisco-ca-00000/sold/"
    got = zillow.parse(
        query("sale", state="sold"),
        target("zillow", url),
        page(url),
        snapshot(url, next_data(_zillow_state(sold))),
    )
    assert fields(got.rows[0])["sold_on"] == "2026-11-23"
    assert fields(got.rows[0])["sold_usd"] == Decimal(780000)


_REDFIN = "https://www.redfin.com/zipcode/98102/apartments-for-rent"
_LARSON = "https://www.redfin.com/WA/Seattle/Example Building/apartment/2"
_BELROY = "https://www.redfin.com/WA/Seattle/Example Building/apartment/1"
_CARDS = f"""168 rentals

- [Example Building | 100 Example St, Seattle, WA 98102]({_LARSON})

  $1,595+/mo

  1 bed1-1.5 bath451-666 sq ft

  3 units match • Laundry in unit

  (206) 555-0100
- [Example Building | 100 Example St, Seattle, WA 98102]({_BELROY})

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
            "addressLocality": "Seattle",
            "addressRegion": "WA",
            "postalCode": "98102",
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
        ld(_redfin_home(_LARSON, "100 Example St", "1", "1595")),
        ld(_redfin_home(_BELROY, "100 Example St", "1", "2495")),
    )
    got = redfin.parse(
        query(destination="98102"), target("redfin", _REDFIN), page(_REDFIN, _CARDS), snap
    )
    larson, belroy = (fields(row) for row in got.rows)
    assert larson["price_basis"] == "from" and larson["baths_high"] == Decimal("1.5")
    assert (larson["sqft"], larson["sqft_high"]) == (451, 666)
    assert belroy["price_basis"] == "unit" and belroy["baths"] == 1 and belroy["sqft"] == 670
    assert got.total == 168 and got.next_url == _REDFIN + "/page-2"
    assert not [c for row in got.rows for c in row.claims if "555-0100" in str(c.value)]


def test_redfin_sold_needs_the_card_date() -> None:
    url = "https://www.redfin.com/CA/San-Francisco/603-Carolina-St-00000/home/730135"
    home = {
        "@type": "SingleFamilyResidence",
        "url": url,
        "numberOfRooms": 2,
        "address": {"streetAddress": "100 Example St", "postalCode": "00000"},
    }
    cards = (
        f"- [100 Example St]({url})\n\n  SOLD SEP 16, 2026\n\n"
        "  $1,200,000 Last sold price\n\n  2 beds2 baths1,050 sq ft\n"
    )
    search = "https://www.redfin.com/zipcode/00000"
    got = redfin.parse(
        query("sale", "00000", state="sold"),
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
        "url": "/apartment-buildings/p1/mb360-mission-bay-san-francisco-ca",
        "address": "100 Example St",
        "city": "San Francisco",
        "state": "CA",
        "zipcode": "00000",
        "neighborhood_name": "Example District",
        "building_name": "Example Building",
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
        "phone": "(415) 555-0100",
        "short_description": "Call A Person at 415-555-0100",
        "listed_on": 1795130516,
    }
    state = (
        "window.__PRELOADED_STATE__ = "
        + __import__("json").dumps(
            {"currentSearch": {"listables": {"listables": [item], "matching": 25}}}
        )
        + ";"
    )
    url = "https://www.zumper.com/apartments-for-rent/san-francisco-ca/mission-bay"
    got = zumper.parse(
        query(destination="Example District, San Francisco, CA"),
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
            "url": "/building/mb360-1200-4th-st-1",
            "typedHomeId": "1_BUILDING_ID",
            "location": {
                "streetAddress": "100 Example St",
                "city": "San Francisco",
                "stateCode": "CA",
                "zipCode": "00000",
            },
            "price": {"__typename": "HOME_PriceRange", "min": 5759, "max": 6127},
            "bedrooms": {"min": 2, "max": 2},
            "floorSpace": {"formattedDimension": "1,070-1,138 sqft"},
            "metadata": {"unifiedListingType": "RENTAL_COMMUNITY"},
        },
        {
            "url": "/home/110-channel-st-309",
            "location": {"streetAddress": "100 Example St #309"},
            "price": {"price": 3500},
            "metadata": {"unifiedListingType": "RENTAL_R4R"},
        },
    ]
    url = "https://www.trulia.com/for_rent/94158_zip/"
    data = {"props": {"searchData": {"homes": homes, "totalHomes": 2}}}
    got = trulia.parse(query(), target("trulia", url), page(url), snapshot(url, next_data(data)))
    assert len(got.rows) == 1  # a room for rent is not a home
    row = fields(got.rows[0])
    assert row["price_basis"] == "from" and row["price_high_usd"] == Decimal(6127)
    assert (row["sqft"], row["sqft_high"]) == (1070, 1138)


def test_hotpads_building_price_spans_every_unit_size() -> None:
    url = "https://hotpads.com/mission-bay-san-francisco-ca/apartments-for-rent"
    item = {
        "@type": "ApartmentComplex",
        "url": "https://hotpads.com/mb360-san-francisco-ca-00000-skfre6/pad",
        "name": "Example Building",
        "address": {"streetAddress": "100 Example St", "postalCode": "00000"},
        "offers": {"@type": "AggregateOffer", "lowPrice": 3739, "highPrice": 7597},
    }
    graph = {
        "@graph": [{"@type": "ItemList", "numberOfItems": 1, "itemListElement": [{"item": item}]}]
    }
    cards = f"- [Example Building]({item['url']})\n\n  $3,739+ /mo\n\n  Studio - 2 beds · 23 units available\n"
    got = hotpads.parse(query(), target("hotpads", url), page(url, cards), snapshot(url, ld(graph)))
    row = fields(got.rows[0])
    assert (row["beds"], row["beds_high"]) == (0, 2) and row["price_scope"] == "all unit sizes"


def test_rentcom_uses_the_filter_match_and_the_page_neighbourhood() -> None:
    listing = {
        "id": "lc1",
        "name": "Azure",
        "address": "100 Example St",
        "urlPathname": "/apartment/azure-lc1",
        "location": {"city": "San Francisco", "stateAbbr": "CA", "zip": "00000"},
        "hoodIds": [194479],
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
                        "shapeId": "194479",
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
    url = "https://www.rent.com/california/san-francisco-apartments/mission-bay-neighborhood"
    got = rentcom.parse(
        query(destination="Example District, San Francisco, CA"),
        target("rentcom", url),
        page(url),
        snapshot(url, next_data(data)),
    )
    row = fields(got.rows[0])
    assert row["rent_usd"] == Decimal(6241) and row["price_basis"] == "from"
    assert row["in_area"] is True and row["beds"] == 2


def test_mlslistings_sold_cards_keep_the_date_and_drop_the_agent() -> None:
    url = "https://www.mlslistings.com/search/result/zip/00000/recentlySold"
    home = "https://www.mlslistings.com/property/sf1/175-bluxome-st-206-san-francisco-ca-00000/17"
    cards = (
        "#### 00000 Recently Sold Real Estate \\& Homes: 92 Results\n\n"
        f"- [100 Example St #206, San Francisco, CA 00000]({home})\n\n"
        "  ###### **$780,000**Sold on Nov 23, 2026\n\n  Condominium\n\n"
        "  MLS #:**SF1****2**Bd**2**Ba**1,068**Sq Ft\n\n  **0.71**Acres Lot**1**Garage\n\n"
        "  Agent:**A Person**Phone:**(415) 555-0100**\n"
    )
    got = mlslistings.parse(
        query("sale", "00000", state="sold"),
        target("mlslistings", url),
        page(url, cards),
        snapshot(url),
    )
    row = fields(got.rows[0])
    assert (row["sold_on"], row["sold_usd"], row["sqft"]) == ("2026-11-23", Decimal(780000), 1068)
    assert row["unit"] == "206" and row["home_type"] == "condominium" and got.total == 92
    assert not [c for c in got.rows[0].claims if "Person" in str(c.value) or "555" in str(c.value)]
