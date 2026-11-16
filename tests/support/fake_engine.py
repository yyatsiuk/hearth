from datetime import UTC, datetime

from hearth.models import Document, ScrapeOptions


class FakeEngine:
    def __init__(self, pages: dict[str, Document] | None = None) -> None:
        self.pages = pages or {}
        self.visited: list[str] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        self.visited.append(url)
        return self.pages.get(
            url, Document(url=url, final_url=url, status="not_found", fetched_at=datetime.now(UTC))
        )

    async def close(self) -> None:
        return None


def page(url: str, *, links: tuple[str, ...] = (), text: str = "Fixture content") -> Document:
    return Document(
        url=url,
        final_url=url,
        status="ok",
        markdown=text,
        title=url.rsplit("/", 1)[-1],
        links=links,
        fetched_at=datetime.now(UTC),
    )
