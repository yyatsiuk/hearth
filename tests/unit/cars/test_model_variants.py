import re
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Coverage, Ref, Row
from hearth.offers.cars.marketplaces.addresses import dropped_model
from hearth.offers.cars.marketplaces.alternate import alternate_targets, first_scope
from hearth.offers.cars.model_variants import model_fits, variant_split


def _compact(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _spaced(value: str) -> str:
    return " ".join(value.casefold().split())


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("CR-V Hybrid", ("CR-V", "Hybrid")),
        ("cr-v  hybrid ", ("cr-v", "Hybrid")),
        ("RAV4 Plug-in Hybrid", ("RAV4", "Plug-in Hybrid")),
        ("Escape Plug-In Hybrid", ("Escape", "Plug-in Hybrid")),
        ("Niro PHEV", ("Niro", "PHEV")),
        ("Prius Prime", ("Prius", "Prime")),
        ("Kona Electric", ("Kona", "Electric")),
        ("Bolt EV", ("Bolt", "EV")),
        ("Grand Cherokee 4xe Hybrid", ("Grand Cherokee 4xe", "Hybrid")),
    ],
)
def test_a_trailing_variant_phrase_splits_from_the_base_model(
    label: str, expected: tuple[str, str]
) -> None:
    assert variant_split(label) == expected


@pytest.mark.parametrize(
    "label",
    ["Camry", "CR-V", "Hybrid", "Plug-in Hybrid", "EV", "Bolt EUV", "EV6", "Ioniq 5", "Hybridx"],
)
def test_no_split_without_a_whole_trailing_phrase_and_a_base(label: str) -> None:
    assert variant_split(label) is None


@pytest.mark.parametrize(
    ("asked", "models", "trims", "fuels", "fits"),
    [
        # The row already names the full label.
        ("CR-V Hybrid", ["CR-V Hybrid"], [], [], True),
        # The base model with the variant on the trim or, for hybrids, the fuel.
        ("CR-V Hybrid", ["CR-V"], ["Hybrid EX"], [], True),
        ("CR-V Hybrid", ["CR-V"], [], ["Hybrid"], True),
        ("CR-V Hybrid", ["CR-V"], ["EX-L"], ["Gasoline"], False),
        ("CR-V Hybrid", ["CR-V"], [], [], False),
        ("CR-V Hybrid", ["Pilot"], ["Hybrid"], ["Hybrid"], False),
        ("CR-V Hybrid", ["CR-V", "CR-V Hybrid"], ["Hybrid"], [], False),
        # Plain Hybrid is the non-plug-in car.
        ("RAV4 Hybrid", ["RAV4"], ["XSE"], ["Plug-In Hybrid"], False),
        ("RAV4 Hybrid", ["RAV4"], ["Prime SE"], ["Hybrid"], False),
        ("RAV4 Hybrid", ["RAV4"], ["Hybrid XLE"], ["Hybrid"], True),
        # Plug-in Hybrid and PHEV accept only plug-ins, under either name.
        ("RAV4 Plug-in Hybrid", ["RAV4"], [], ["Plug-In Hybrid"], True),
        ("RAV4 Plug-in Hybrid", ["RAV4"], ["Hybrid LE"], ["Hybrid"], False),
        ("Niro PHEV", ["Niro"], [], ["Plug-in Hybrid"], True),
        ("Escape Plug-in Hybrid", ["Escape"], ["PHEV SE"], [], True),
        # Electric may show on the fuel; EV never by fuel alone: a Bolt EUV is electric too.
        ("Kona Electric", ["Kona"], ["SEL"], ["Electric"], True),
        ("Kona Electric", ["Kona"], ["SEL"], ["Gasoline"], False),
        ("Bolt EV", ["Bolt"], ["LT"], ["Electric"], False),
        ("Bolt EV", ["Bolt"], ["EUV Premier"], ["Electric"], False),
        ("Bolt EV", ["Bolt"], ["EV LT"], [], True),
        ("Bolt EV", ["Bolt EUV"], ["LT"], ["Electric"], False),
        ("Prius Prime", ["Prius"], ["Prime SE"], [], True),
        ("Prius Prime", ["Prius"], ["LE"], ["Plug-In Hybrid"], False),
        # A label without a variant word keeps the exact rule.
        ("Camry", ["Camry"], [], [], True),
        ("Camry", ["Camry Hybrid"], ["Hybrid"], ["Hybrid"], False),
    ],
)
def test_a_base_model_row_fits_only_when_it_shows_the_variant(
    asked: str, models: list[str], trims: list[str], fuels: list[str], fits: bool
) -> None:
    assert model_fits(asked, models, trims, fuels, key=_spaced) is fits


def test_the_callers_spelling_rule_decides_the_base_equality() -> None:
    assert model_fits("CR-V Hybrid", ["CRV"], ["Hybrid Touring"], [], key=_compact)
    assert not model_fits("CR-V Hybrid", ["CRV"], ["Hybrid Touring"], [], key=_spaced)


_AUTOTRADER = "https://www.autotrader.com/cars-for-sale"
_TRUECAR = "https://www.truecar.com/used-cars-for-sale/listings"


@pytest.mark.parametrize(
    ("requested", "landed", "dropped"),
    [
        # Observed 2026-11-26: Autotrader sends an unknown model to its make and city page.
        (
            f"{_AUTOTRADER}/honda/cr-v-hybrid/seattle-wa?zip=98101&searchRadius=100",
            f"{_AUTOTRADER}/honda/seattle-wa?zip=98101&searchRadius=100",
            True,
        ),
        (
            f"{_AUTOTRADER}/cars-under-30000/chevrolet/bolt-ev/seattle-wa?zip=98101",
            f"{_AUTOTRADER}/cars-under-30000/chevrolet/seattle-wa?zip=98101",
            True,
        ),
        (
            f"{_TRUECAR}/honda/crvhybrid/location-seattle-wa/",
            f"{_TRUECAR}/honda/location-seattle-wa/",
            True,
        ),
        # Any other landing is not the publisher dropping the model.
        (
            f"{_AUTOTRADER}/honda/cr-v-hybrid/seattle-wa",
            f"{_AUTOTRADER}/honda/cr-v-hybrid/seattle-wa",
            False,
        ),
        (f"{_AUTOTRADER}/honda/cr-v-hybrid/seattle-wa", f"{_AUTOTRADER}/honda/tacoma-wa", False),
        (f"{_AUTOTRADER}/honda/cr-v-hybrid/seattle-wa", f"{_AUTOTRADER}/acura/seattle-wa", False),
        (f"{_AUTOTRADER}/honda/cr-v-hybrid/seattle-wa", f"{_AUTOTRADER}/seattle-wa", False),
        (
            f"{_AUTOTRADER}/honda/cr-v-hybrid/seattle-wa",
            "https://www.example.com/cars-for-sale/honda/seattle-wa",
            False,
        ),
        (
            f"{_TRUECAR}/toyota/rav4-hybrid/location-seattle-wa/",
            f"{_TRUECAR}/toyota/rav4/year-2020-2023/fuel-hybrid/location-seattle-wa/",
            False,
        ),
        (f"{_TRUECAR}/honda/crvhybrid/location-seattle-wa/", f"{_TRUECAR}/", False),
    ],
)
def test_only_a_landing_without_the_model_segment_is_a_dropped_model(
    requested: str, landed: str, dropped: bool
) -> None:
    assert dropped_model(requested, landed) is dropped


def _batch(source: str, status: str, reason: str, *rows: dict[str, str]) -> Batch:
    ref = Ref(source=source, url=f"https://www.{source}.com/", read_at=_AT, locator="card")
    return Batch(
        rows=tuple(
            Row(
                key=f"{source}/{index}",
                kind="listing",
                refs=(ref,),
                claims=tuple(
                    Claim(field=field, value=value, unit=None, refs=(ref,))
                    for field, value in row.items()
                ),
            )
            for index, row in enumerate(rows)
        ),
        coverage=(Coverage(source=source, url=ref.url, read_at=_AT, status=status, reason=reason),),
    )


_AT = datetime(2026, 11, 26, tzinfo=UTC)
_SEARCH = {"kind": "listings", "zip": "98101", "place": "seattle-wa", "radius_mi": 100}


def test_a_variant_label_reads_the_base_model_first() -> None:
    variant = CarQuery.model_validate({**_SEARCH, "make": "Honda", "model": "CR-V Hybrid"})
    assert first_scope(variant).model == "CR-V"
    plain = CarQuery.model_validate({**_SEARCH, "make": "Toyota", "model": "Camry"})
    assert first_scope(plain) is plain


def test_the_full_label_is_retried_only_where_the_base_page_showed_no_variant() -> None:
    q = CarQuery.model_validate({**_SEARCH, "make": "Honda", "model": "CR-V Hybrid"})
    plain = {"make": "Honda", "model": "CR-V", "trim": "EX"}
    hybrid = {"make": "Honda", "model": "CR-V", "trim": "Hybrid EX"}
    batches = (
        _batch("autotempest", "partial", "Read cards.", plain),
        _batch("truecar", "partial", "Read cards.", plain, hybrid),
        _batch("autotrader", "error", "Public read reached its deadline."),
    )
    retries = alternate_targets(q, batches)
    assert [(t.source, parse_qs(urlsplit(t.url).query)["model"]) for t in retries] == [
        ("autotempest", ["crvhybrid"])
    ]


def test_a_label_without_a_variant_still_retries_its_other_spelling() -> None:
    q = CarQuery.model_validate({**_SEARCH, "make": "Ford", "model": "F-150"})
    (retry,) = alternate_targets(q, (_batch("autotempest", "empty", "No cards."),))
    assert parse_qs(urlsplit(retry.url).query)["model"] == ["f-150"]
