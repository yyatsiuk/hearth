from datetime import UTC, datetime

from tests.unit.cars.records.test_investigations import binary, catalog, record, zipped

from hearth.config import paths
from hearth.offers.cars.contracts import CarQuery
from hearth.offers.cars.official.investigations import ARCHIVE_URL, CATALOG_URL
from hearth.offers.cars.problems.analysis import year_row
from hearth.offers.cars.problems.investigations import fill_investigations


async def test_one_verified_release_for_multiple_years_and_no_unverified_zero():
    q = CarQuery(kind="facts", topic="complaints", years=(2019, 2019), make="Honda", model="CR-V")
    seen = []

    async def read(t):
        seen.append(t.url)
        if t.url == CATALOG_URL:
            return catalog("01/01/2020 01:00:00 AM ET")
        assert t.url == ARCHIVE_URL
        body = zipped(record() + record("EA21001").replace(b"2019", b"2020"))
        return binary(paths().out_dir, body).model_copy(update={"fetched_at": datetime.now(UTC)})

    years = tuple(year_row(y, ()) for y in range(2019, 2022))
    filled, failures = await fill_investigations(q, read, years)
    assert not failures and seen == [CATALOG_URL, ARCHIVE_URL]
    assert [r.investigations for r in filled] == [1, 1, None]
    assert filled[0].investigation_source.url == ARCHIVE_URL
    assert (await fill_investigations(q, read, years))[0] == filled
    assert seen == [CATALOG_URL, ARCHIVE_URL, CATALOG_URL]
