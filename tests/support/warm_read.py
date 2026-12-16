"""A read whose duration says how hearth settles a page, not how fast Chrome starts."""

from hearth.engine import Engine
from hearth.models import Document, ScrapeOptions


async def read_warm(engine: Engine, url: str) -> Document:
    """Read `url` twice and return the second reading.

    The first page of a new Chrome also pays for its start. On a Windows machine, loading the
    fonts for Japanese text took up to two seconds there and nothing afterwards.
    """
    await engine.scrape(url, ScrapeOptions(fresh=True))
    return await engine.scrape(url, ScrapeOptions(fresh=True))
