"""Public selector spellings and strict filter boundaries, without network reads."""

import base64
import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from hearth.cars.contracts import Batch, CarQuery
from hearth.cars.dealers.addresses import targets as retail_targets
from hearth.cars.marketplaces.addresses import Address, address, same_selector, search_url
from hearth.cars.registry import providers
from hearth.models import Document

# Display label, AutoTempest key, Autotrader/CarMax path, TrueCar/Carvana path.
_MODELS = (
    ("Ford", "F-150", "f150", "f150", "f-150"),
    ("Ford", "F-250", "f250", "f250", "f-250"),
    ("Honda", "CR-V", "crv", "cr-v", "cr-v"),
    ("Honda", "HR-V", "hrv", "hr-v", "hr-v"),
    ("Mazda", "CX-5", "cx5", "cx-5", "cx-5"),
    ("Mazda", "CX-30", "cx30", "cx-30", "cx-30"),
    ("Toyota", "RAV4", "rav4", "rav4", "rav4"),
    ("Tesla", "Model 3", "model3", "model-3", "model-3"),
    ("Tesla", "Model Y", "modely", "model-y", "model-y"),
    ("Jeep", "Grand Cherokee", "grandcherokee", "grand-cherokee", "grand-cherokee"),
    ("BMW", "3 Series", "3series", "3-series", "3-series"),
    ("Ford", "Bronco Sport", "broncosport", "bronco-sport", "bronco-sport"),
    ("Hyundai", "Santa Fe", "santafe", "santa-fe", "santa-fe"),
    ("Toyota", "Camry", "camry", "camry", "camry"),
    ("Honda", "Civic", "civic", "civic", "civic"),
    ("Volvo", "XC90", "xc90", "xc90", "xc90"),
)


@pytest.mark.parametrize(("make", "model", "compact", "short", "hyphen"), _MODELS)
def test_generated_search_forms(
    make: str, model: str, compact: str, short: str, hyphen: str
) -> None:
    q = CarQuery(kind="listings", market="used", make=make, model=model, zip="75201")
    paths = {
        "autotrader": f"/cars-for-sale/{make.lower()}/{short}/dallas-tx",
        "truecar": f"/used-cars-for-sale/listings/{make.lower()}/{hyphen}/location-dallas-tx/",
        "carvana": f"/cars/{make.lower()}-{hyphen}",
        "carmax": f"/cars/{make.lower()}/{short}",
    }
    participants = set()
    for provider in providers():
        if not (targets := provider.targets(q)):
            continue
        (target,) = targets
        assert provider.matches(target.url)
        parts = urlsplit(target.url)
        if provider.key == "autotempest":
            assert parse_qs(parts.query)["model"] == [compact]
        elif provider.key == "lithia":
            assert parse_qs(parts.query)["model"] == [model]
        else:
            assert parts.path == paths[provider.key]
        participants.add(provider.key)
    assert participants == {*paths, "lithia", "autotempest"}


def test_filtered_dealer_and_delivery_routes() -> None:
    q = CarQuery(
        kind="listings",
        market="used",
        make="Toyota",
        model="Camry",
        years=(2019, 2022),
        price_usd=(None, 25000),
        miles=(10000, 80000),
        zip="98101",
        radius_mi=50,
    )
    sources = {p.key: p for p in providers()}
    lithia = sources["lithia"].targets(q)[0].url
    assert parse_qs(urlsplit(lithia).query) == {
        "make": ["Toyota"],
        "model": ["Camry"],
        "geoZip": ["98101"],
        "geoRadius": ["50"],
        "year": ["2019-2022"],
        "internetPrice": ["-25000"],
        "odometer": ["10000-80000"],
    }
    carmax = sources["carmax"].targets(q)[0].url
    assert parse_qs(urlsplit(carmax).query) == {
        "location": ["seattle wa"],
        "price": ["25000"],
        "year": ["2019-2022"],
        "mileage": ["80000"],
    }
    carvana = sources["carvana"].targets(q)[0].url
    encoded = parse_qs(urlsplit(carvana).query)["cvnaid"][0]
    assert json.loads(base64.b64decode(encoded)) == {
        "filters": {
            "makes": [{"name": "Toyota", "parentModels": [{"name": "Camry"}]}],
            "year": {"min": 2019, "max": 2022},
            "price": {"max": 25000},
            "mileage": {"min": 10000, "max": 80000},
        }
    }
    for key, url in (("carvana", carvana), ("lithia", lithia)):
        assert sources[key].matches(url)
        assert not sources[key].matches(url + "&extra=100")
    for value in (
        {"filters": {"zip": "98101"}},
        {"filters": []},
        {
            "filters": {
                "makes": [{"name": "Toyota", "parentModels": [{"name": "Camry"}]}],
                "mileage": {"max": "100;extra"},
            }
        },
    ):
        raw = base64.b64encode(json.dumps(value).encode()).decode()
        assert not sources["carvana"].matches(
            "https://www.carvana.com/cars/filters?" + urlencode({"cvnaid": raw})
        )


@pytest.mark.parametrize("make,model", [(m, n) for m, n, *_ in _MODELS])
def test_alternate_is_distinct_admitted_and_preserves_filters(make: str, model: str) -> None:
    q = CarQuery(
        kind="listings",
        market="used",
        make=make,
        model=model,
        years=(2019, 2022),
        zip="98101",
        radius_mi=50,
    )
    by_name = {p.key: p for p in providers()}
    has_alternate = model not in {"Camry", "Civic"}
    for source in ("autotrader", "truecar", "autotempest"):
        first, second = search_url(source, q), search_url(source, q, alternate=True)
        assert first
        if not has_alternate:
            assert second is None
            continue
        assert second and first != second and by_name[source].matches(second)
        a, b = (parse_qs(urlsplit(url).query) for url in (first, second))
        if source == "autotempest":
            assert a.pop("model") != b.pop("model")
        assert a == b
    for source in ("lithia", "carmax", "carvana"):
        (primary,) = retail_targets(source, q)
        attempts = retail_targets(source, q, alternate=True)
        if not has_alternate:
            assert attempts == ()
            continue
        (second,) = attempts
        assert second.url != primary.url and by_name[source].matches(second.url)
        primary_args, alternate_args = (parse_qs(urlsplit(t.url).query) for t in (primary, second))
        if source == "lithia":
            assert primary_args.pop("model") != alternate_args.pop("model")
        elif source == "carvana":
            filters, alt_filters = (
                json.loads(base64.b64decode(params.pop("cvnaid")[0]))["filters"]
                for params in (primary_args, alternate_args)
            )
            assert filters.pop("makes") != alt_filters.pop("makes")
            assert filters == alt_filters
        assert primary_args == alternate_args
        assert (
            retail_targets(source, q.model_copy(update={"urls": (primary.url,)}), alternate=True)
            == ()
        )


def test_alternate_search_card_can_use_either_spelling() -> None:
    q = CarQuery(kind="listings", make="Honda", model="CR-V", market="used")
    carmax = next(p for p in providers() if p.key == "carmax")
    (t,) = retail_targets("carmax", q, alternate=True)
    for label in ("CR-V", "CRV"):
        doc = Document(
            url=t.url,
            final_url=t.url,
            status="ok",
            fetched_at=datetime.now(UTC),
            markdown=f"- [2020 Honda {label} EX](/car/1234)\n  $18,998\n  60K mi",
        )
        (row,) = carmax.parse(q, t, doc).rows
        assert [c.value for c in row.claims if c.field == "model"] == ["CR-V"]


def test_filtered_search_is_never_admitted_on_vehicle_detail_pages() -> None:
    carmax = next(p for p in providers() if p.key == "carmax")
    assert not carmax.matches("https://www.carmax.com/car/123?location=seattle+wa")


@pytest.mark.parametrize(
    ("source", "initial", "alias", "neighbor"),
    (
        (
            "autotrader",
            "/cars-for-sale/honda/crv/dallas-tx",
            "/cars-for-sale/honda/cr-v/dallas-tx",
            "/cars-for-sale/honda/cr-z/dallas-tx",
        ),
        (
            "truecar",
            "/used-cars-for-sale/listings/honda/cr-v/location-dallas-tx/",
            "/used-cars-for-sale/listings/honda/crv/location-dallas-tx/",
            "/used-cars-for-sale/listings/honda/crv/location-austin-tx/",
        ),
    ),
)
def test_canonical_model_redirect_keeps_make_model_and_market(
    source: str, initial: str, alias: str, neighbor: str
) -> None:
    def route(path: str) -> Address:
        result = address(source, "https://www." + source + ".com" + path)
        assert result
        return result

    assert same_selector(source, route(initial), route(alias))
    assert not same_selector(source, route(initial), route(neighbor))


def test_filtered_retail_redirect_must_still_identify_the_same_model() -> None:
    q = CarQuery(kind="listings", make="Honda", model="CR-V", market="used")
    provider = next(p for p in providers() if p.key == "carvana")
    (t,) = retail_targets("carvana", q.model_copy(update={"years": (2019, 2022)}))
    body = "- [2020 Honda CR-V EX](/vehicle/4321)\n  $18,998\n  60K mi"

    def parse(model: str) -> Batch:
        doc = Document(
            url=t.url,
            final_url=f"https://www.carvana.com/cars/honda-{model}",
            status="ok",
            fetched_at=datetime.now(UTC),
            markdown=body,
        )
        return provider.parse(q, t, doc)

    assert len(parse("crv").rows) == 1
    assert not parse("cr-z").rows
