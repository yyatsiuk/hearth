from tests.unit.cars.marketplaces.test_structured_inventory import BASE, QUERY, TARGET, VDP, json_ld

from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.offers.cars.marketplaces.provider import InventoryProvider
from hearth.offers.cars.marketplaces.structured import InventoryDocument
from hearth.offers.cars.reader import PublicReader


class DirectInventory:
    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        return BASE

    async def close(self) -> None:
        pass

    async def scrape_with_artifact(self, url: str, options: ScrapeOptions) -> ScrapeResult:
        assert options.fresh and options.fallback is False and options.browser_recovery is False
        return ScrapeResult(
            BASE,
            snapshot=json_ld(
                {
                    "@type": "Car",
                    "name": "2020 Toyota Camry SE",
                    "url": VDP,
                    "offers": {"priceCurrency": "USD", "price": 18000},
                }
            ),
        )


async def test_direct_public_reader_projects_snapshot_only_cards() -> None:
    reader = PublicReader(DirectInventory(), QUERY, families=(InventoryProvider("autotrader"),))
    doc = await reader(TARGET)
    assert isinstance(doc, InventoryDocument)
    assert [r.key for r in doc.inventory] == ["autotrader/100001"]
