"""HTTP-only stand-in for manual service checks; not a production HTML extractor."""

from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from hearth.config import Settings
from hearth.egress.guarded import GuardedTransport
from hearth.models import BlockInfo, DocStats, Document, ScrapeOptions, Status
from hearth.policy.gate import PolicyGate
from hearth.ports import DocumentCache, Gatekeeper
from hearth.text.urls import normalize_url


class Links(HTMLParser):
    def __init__(self, url: str) -> None:
        super().__init__()
        self.url = url
        self.links: list[str] = []
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(urljoin(self.url, href))

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data


class HttpEngine:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        cache: DocumentCache | None = None,
        gate: Gatekeeper | None = None,
    ) -> None:
        self._gate = gate or PolicyGate(settings)
        self._cache = cache
        self._http = httpx.AsyncClient(
            follow_redirects=False, trust_env=False, transport=GuardedTransport(self._gate)
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        options = options or ScrapeOptions()
        try:
            original = normalize_url(url)
            current = original
            for attempt in range(6):
                async with self._gate.slot(current) as admission:
                    if not admission.allowed:
                        return self._error(url, admission.reason or "Policy denied")
                    if attempt == 0 and self._cache:
                        cached = await self._cache.get(original, options)
                        if cached:
                            return cached
                    response = await self._http.get(current, timeout=options.timeout_s)
                if response.is_redirect:
                    current = normalize_url(urljoin(current, response.headers.get("location", "")))
                    continue
                document = self._document(original, current, response)
                if self._cache:
                    await self._cache.put(original, options, document)
                return document
            return self._error(url, "Redirect limit exceeded")
        except (httpx.HTTPError, ValueError) as exc:
            return self._error(url, type(exc).__name__)

    @staticmethod
    def _error(url: str, reason: str) -> Document:
        return Document(
            url=url,
            final_url=url,
            status="error",
            error=reason,
            tier="direct",
            fetched_at=datetime.now(UTC),
        )

    @staticmethod
    def _document(url: str, final_url: str, response: httpx.Response) -> Document:
        parser = Links(final_url)
        parser.feed(response.text)
        status: Status = "ok"
        block = None
        if response.status_code in (403, 429):
            status = "blocked"
            block = BlockInfo(
                kind=f"http_{response.status_code}",
                evidence="HTTP refused request",
                suggestion="Use a human-operated browser; do not retry this tool.",
            )
        elif response.status_code in (404, 410):
            status = "not_found"
        elif response.is_error:
            status = "error"
        return Document(
            url=url,
            final_url=final_url,
            status=status,
            http_status=response.status_code,
            title=parser.title,
            markdown=response.text if status == "ok" else "",
            tier="direct",
            block=block,
            links=tuple(parser.links),
            fetched_at=datetime.now(UTC),
            stats=DocStats(
                words=len(response.text.split()), chars=len(response.text), links=len(parser.links)
            ),
        )
