"""Public endpoint orchestration; every request goes through admission and caps."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from hearth.config import Settings
from hearth.config.github_auth import api_origin, github_credentials
from hearth.engine.adapters import (
    arxiv,
    github,
    google_files,
    hackernews,
    huggingface,
    ncbi,
    official,
    official_urls,
    package_stats,
    pubchem,
    reddit,
    registries,
    rxiv,
    stackexchange,
)
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.adapters.cooldown import EndpointCooldown, endpoint_host
from hearth.engine.adapters.errors import AdapterEndpointError
from hearth.engine.adapters.reddit_auth import application_token
from hearth.engine.direct.client import DirectClient, RawResource, content_kind
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import (
    RequestBudget,
    check_host_pause,
    current_budget,
    request_deadline,
)

STACK_API = "api.stackexchange.com"
# Ends a request nobody waited for yet, so that its host is not blamed for the time running out.
_NOT_AWAITED = "not awaited"


class _MoreData(BaseModel):
    things: tuple[reddit.Thing, ...]


class _MoreResult(BaseModel):
    data: _MoreData
    errors: tuple[object, ...] = ()


class _More(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    # Use an alias because BaseModel already has a json method.
    result: _MoreResult = Field(alias="json")


def _without_key(url: str) -> str:
    parts = urlsplit(url)
    query = urlencode([(key, value) for key, value in parse_qsl(parts.query) if key != "key"])
    return urlunsplit(parts._replace(query=query))


async def no_browser(url: str) -> RawResource:
    raise ValueError("Copy lookups are JSON APIs read directly, never through the browser")


class FetchContext:
    def __init__(
        self,
        url: str,
        direct: DirectClient,
        gate: Gatekeeper,
        browser: Callable[[str], Awaitable[RawResource]],
        settings: Settings,
        deadline: float,
        cooldown: EndpointCooldown | None = None,
    ) -> None:
        self.url, self.direct, self.gate = url, direct, gate
        self.browser, self.settings, self._deadline = browser, settings, deadline
        self.cooldown = cooldown if cooldown is not None else EndpointCooldown()
        self.resources: list[RawResource] = []

    @property
    def deadline(self) -> float:
        return request_deadline(self._deadline)

    def companion_budget(self, limit_s: float, *, reserve_s: float) -> RequestBudget:
        """Bound optional work and inherit the enclosing request's admission accounting."""
        parent = current_budget.get()
        left = self.deadline - time.monotonic() - reserve_s
        seconds = max(0.0, min(limit_s, left))
        return RequestBudget(
            seconds,
            exclude_queue=bool(parent and parent.exclude_queue),
            deadline_bound=left < limit_s,
        )

    async def fetch(
        self,
        url: str,
        *,
        browser: bool = False,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
        one_hop: bool = False,
    ) -> RawResource:
        host = endpoint_host(url)
        remembered = self.cooldown.remembered(host)
        if isinstance(remembered, RawResource):
            raise AdapterEndpointError(remembered)
        if remembered is not None:
            # A new exception for each page: one instance must not be raised in several tasks.
            raise type(remembered)(*remembered.args)
        check_host_pause(self.gate, url, self.deadline)
        try:
            # A publisher-specific identity must never follow a redirect to another origin.
            async with self.cooldown.paced_endpoint(url):
                if one_hop:
                    resource = await self.direct._request(
                        url, max(0.01, self.deadline - time.monotonic()), max_bytes, headers or {}
                    )
                else:
                    resource = await self._fetch(url, browser, headers, max_bytes)
        except (httpx.TimeoutException, TimeoutError):
            self.cooldown.timed_out(host, TimeoutError(f"Adapter endpoint {host} timed out"))
            raise
        except asyncio.CancelledError as end:
            # The request deadline ran out while this endpoint had not answered.
            budget = current_budget.get()
            if budget is not None and budget.expired and _NOT_AWAITED not in end.args:
                self.cooldown.timed_out(host, TimeoutError(f"Adapter endpoint {host} timed out"))
            raise
        self.cooldown.answered(resource)
        # Stack Exchange keys are request-only, never part of replay artifacts.
        resource = replace(
            resource, url=_without_key(resource.url), final_url=_without_key(resource.final_url)
        )
        if resource.status != 200:
            raise AdapterEndpointError(resource)
        self.resources.append(resource)
        return resource

    async def github_api(
        self, url: str, *, headers: Mapping[str, str] | None = None, max_bytes: int | None = None
    ) -> RawResource:
        if not api_origin(url):
            raise ValueError("GitHub request left its API host")
        settings = self.gate.settings if isinstance(self.gate, PolicyGate) else self.settings
        auth = github_credentials(settings.adapters.github)
        token = await auth.get()
        for attempt in range(2):
            request_headers = dict(headers or {})
            if token.value:
                request_headers["Authorization"] = "Bearer " + token.value.get_secret_value()
            try:
                return await self.fetch(url, headers=request_headers, max_bytes=max_bytes)
            except AdapterEndpointError as exc:
                raw = exc.resource
                if not api_origin(raw.final_url):
                    raise
                if raw.status in {403, 429} and raw.headers.get("x-ratelimit-remaining") == "0":
                    raise AdapterEndpointError(raw, quota=token.quota_message(raw.headers)) from exc
                if attempt or raw.status != 401 or not token.value:
                    raise
                token = await auth.get(rejected=token)
        raise AssertionError("GitHub retry exhausted")

    async def _fetch(
        self, url: str, browser: bool, headers: Mapping[str, str] | None, max_bytes: int | None
    ) -> RawResource:
        return (
            await self.browser(url)
            if browser
            else await self.direct.fetch(
                url,
                timeout=max(0.01, self.deadline - time.monotonic()),
                headers=headers,
                # None keeps the direct reader's own cap (5 MB for JSON and text).
                max_bytes=max_bytes,
            )
        )


async def _reddit(ctx: FetchContext, endpoint: str) -> str:
    token = await application_token(ctx)
    headers = {"Authorization": "Bearer " + token}
    match = re.search(r"/comments/([a-z0-9]+)", endpoint)
    if match is None:
        raise ValueError("Invalid Reddit thread URL")
    endpoint = f"https://oauth.reddit.com/comments/{match[1]}?raw_json=1&limit=500&depth=10"
    resource = await ctx.fetch(endpoint, headers=headers)
    initial = await asyncio.to_thread(json.loads, resource.body)
    post, _ = await asyncio.to_thread(reddit.parts, initial)
    extra: tuple[object, ...] = ()
    attempted: set[str] = set()
    while pending := await asyncio.to_thread(reddit.pending, initial, extra):
        batch = tuple(c for c in pending if c not in attempted)[:100]
        if not batch:
            raise ValueError("Reddit did not supply all requested comments")
        attempted.update(batch)
        parts = urlsplit(endpoint)
        query = urlencode(
            {
                "api_type": "json",
                "raw_json": 1,
                "link_id": post.name or "t3_" + post.id,
                "children": ",".join(batch),
                "sort": "confidence",
            }
        )
        raw = await ctx.fetch(
            f"{parts.scheme}://{parts.netloc}/api/morechildren?{query}", headers=headers
        )
        extra += await asyncio.to_thread(_more_things, raw.body)
    return "reddit"


def _more_things(body: bytes) -> tuple[object, ...]:
    result = _More.model_validate_json(body).result
    if result.errors:
        raise ValueError("Reddit morechildren returned an API error")
    return tuple(thing.model_dump() for thing in result.data.things)


async def _stack(ctx: FetchContext, match: tuple[str, str]) -> str:
    site, identifier = match
    params: dict[str, str | int] = {
        "site": site,
        "filter": "withbody",
        "pagesize": 100,
        "sort": "votes",
        "order": "desc",
    }
    if key := ctx.settings.adapters.stackexchange.api_key:
        params["key"] = key.get_secret_value()
    query = urlencode(params)
    base = f"https://api.stackexchange.com/2.3/questions/{identifier}"
    raw = await ctx.fetch(f"{base}?{query}")
    question = await asyncio.to_thread(stackexchange.Envelope.model_validate_json, raw.body)
    post_ids = [entry.question_id for entry in question.items if entry.question_id]
    if question.backoff:
        await asyncio.sleep(question.backoff)
    for page in range(1, 101):
        raw = await ctx.fetch(f"{base}/answers?{query}&page={page}")
        envelope = await asyncio.to_thread(stackexchange.Envelope.model_validate_json, raw.body)
        post_ids.extend(entry.answer_id for entry in envelope.items if entry.answer_id)
        if not envelope.has_more:
            if envelope.quota_remaining == 0 and post_ids:
                raise _stack_exhausted(ctx, "comments", envelope)
            if envelope.backoff:
                await asyncio.sleep(envelope.backoff)
            await _stack_comments(ctx, post_ids, query)
            return "stackexchange"
        if envelope.quota_remaining == 0:
            raise _stack_exhausted(ctx, "all answers", envelope)
        if envelope.backoff:
            await asyncio.sleep(envelope.backoff)
    raise ValueError("Stack Exchange pagination limit reached")


async def _stack_comments(ctx: FetchContext, post_ids: list[int], query: str) -> None:
    # Batch post ids, then paginate: one popular post must not hide another answer's correction.
    for start in range(0, len(post_ids), 100):
        identifiers = ";".join(str(value) for value in post_ids[start : start + 100])
        for page in range(1, 101):
            raw = await ctx.fetch(
                f"https://api.stackexchange.com/2.3/posts/{identifiers}/comments?{query}&page={page}"
            )
            envelope = await asyncio.to_thread(
                stackexchange.CommentEnvelope.model_validate_json, raw.body
            )
            more = envelope.has_more or start + 100 < len(post_ids)
            if envelope.quota_remaining == 0 and more:
                raise _stack_exhausted(ctx, "comments", envelope)
            if envelope.backoff and more:
                await asyncio.sleep(envelope.backoff)
            if not envelope.has_more:
                break
        else:
            raise ValueError("Stack Exchange comment pagination limit reached")


def _stack_exhausted(
    ctx: FetchContext, missing: str, envelope: stackexchange.Envelope
) -> Exception:
    error = ValueError(f"Stack Exchange quota exhausted before {missing} arrived")
    return ctx.cooldown.exhausted(STACK_API, error, envelope.backoff or None)


async def _github_pages(ctx: FetchContext, url: str) -> None:
    for _ in range(100):
        raw = await ctx.github_api(url)
        await asyncio.to_thread(TypeAdapter(tuple[dict[str, object], ...]).validate_json, raw.body)
        next_link = re.search(r'<([^>]+)>;\s*rel="next"', raw.headers.get("link", ""))
        if not next_link:
            return
        url = next_link[1]
        if not api_origin(url):
            raise ValueError("GitHub pagination left its API host")
    raise ValueError("GitHub pagination limit reached")


async def _github(ctx: FetchContext, match: tuple[str, str]) -> str:
    kind, endpoint = match
    if kind == "blob":
        await ctx.fetch(endpoint)
        return "github_blob"
    await ctx.github_api(endpoint)
    if kind == "readme":
        return "github_readme"
    await _github_pages(ctx, endpoint + "/comments?per_page=100")
    if kind == "pull":
        pull = endpoint.replace("/issues/", "/pulls/")
        await _github_pages(ctx, pull + "/comments?per_page=100")
        await _github_pages(ctx, pull + "/reviews?per_page=100")
    return "github_thread"


# PyPI's project JSON lists every file of every release: aiohttp's was 9,472,099 bytes on
# 2026-11-20, over the direct reader's 5 MB cap for JSON, so its page fell to the browser.
PYPI_MAX_BYTES = 32 * 1024 * 1024


async def _npm_readme(ctx: FetchContext, raw: RawResource) -> None:
    source = await asyncio.to_thread(registries.npm_version_source, raw.body)
    if source is None:
        return
    # The registry omits README from current /latest payloads; fetch that exact package file.
    listing = await ctx.fetch(f"https://data.jsdelivr.com/v1/package/npm/{source}/flat")
    path = await asyncio.to_thread(registries.npm_readme_path, listing.body)
    readme = await ctx.fetch(f"https://cdn.jsdelivr.net/npm/{source}{path}")
    if (
        not readme.body.strip()
        or content_kind(readme.body, readme.headers.get("content-type", "")) == "html"
    ):
        raise ValueError("npm README endpoint did not return readable Markdown")


async def _optional_record(
    ctx: FetchContext, endpoint: str, *, limit_s: float = float("inf")
) -> RawResource | None:
    try:
        # Publication metadata is part of the answer. Give it the remaining request
        # time, reserving a little to return the original record if the lookup times out.
        async with ctx.companion_budget(limit_s, reserve_s=0.5):
            return await ctx.fetch(endpoint)
    except (ValueError, OSError, httpx.HTTPError) as exc:
        logging.getLogger(__name__).info("Preprint companion unavailable: %s", type(exc).__name__)
        return None


async def _rxiv(ctx: FetchContext, item: rxiv.Record) -> None:
    try:
        page = await ctx.fetch(ctx.url)
    except AdapterEndpointError as exc:
        if exc.resource.status not in {403, 429} and exc.resource.status < 500:
            raise
        page = None
    except (httpx.TransportError, TimeoutError):
        page = None
    # The publisher sometimes declines HTML while its public revision records are readable.
    if page is None:
        await ctx.fetch(item.details)
    await _optional_record(ctx, item.endpoint)


async def _arxiv(ctx: FetchContext, item: arxiv.Paper) -> str:
    record_host = endpoint_host(item.record_url)
    if ctx.cooldown.remembered(record_host) is not None:
        await ctx.fetch(item.record_url)  # Raises what is remembered, before any request.
    # Three services, none of which needs another's answer. In a row they took 4-5 s longer,
    # 3 s of it the pause arXiv asks for between two record calls (2026-12-24).
    parts = [
        asyncio.create_task(part)
        for part in (ctx.fetch(item.record_url), _arxiv_text(ctx, item), _arxiv_index(ctx, item))
    ]
    try:
        for part in parts:
            await part
    finally:
        for part in parts:
            part.cancel(_NOT_AWAITED)
        await asyncio.gather(*parts, return_exceptions=True)
    return "arxiv"


async def _arxiv_text(ctx: FetchContext, item: arxiv.Paper) -> None:
    try:
        await ctx.fetch(item.text_url)
    except AdapterEndpointError:
        if item.pdf:
            raise
        # Papers without a LaTeX source have no HTML edition; read the PDF instead.
        await ctx.fetch(item.pdf_url)


async def _arxiv_index(ctx: FetchContext, item: arxiv.Paper) -> None:
    # An unavailable journal/citation index must not cost the paper its own record.
    work = arxiv.index_object(await _optional_record(ctx, item.work_url))
    if work and (work_id := re.fullmatch(r"https://openalex.org/(W[0-9]+)", str(work.get("id")))):
        await _optional_record(ctx, arxiv.citing_url(work_id[1]), limit_s=5.0)


async def _huggingface(ctx: FetchContext, card: huggingface.Card) -> bool:
    try:
        metadata = await ctx.fetch(card.api_url)
    except AdapterEndpointError:
        # Not a public repository (a private one, or another page with a two-part path):
        # the browser shows whatever the site shows.
        return False
    if not await asyncio.to_thread(huggingface.is_repository, metadata.body):
        return False
    try:
        await ctx.fetch(card.readme_url)
    except AdapterEndpointError as error:
        # A repository without a README still has its metadata. Any other answer (a gated
        # repository refuses its files) hides a card the page itself still shows.
        return error.resource.status == 404
    return True


async def _registry(ctx: FetchContext, registry: tuple[str, str], options: ScrapeOptions) -> str:
    name, endpoint = registry
    compact = options.mode == "main" and not options.screenshots
    if name == "npm":
        raw = await ctx.fetch(endpoint + "/latest")
        if not compact:
            await _npm_readme(ctx, raw)
        elif urlsplit(ctx.url).hostname in {"npmjs.com", "www.npmjs.com"}:
            try:
                async with ctx.companion_budget(5, reserve_s=1.0):
                    await _npm_readme(ctx, raw)
            except (ValueError, OSError, httpx.HTTPError) as exc:
                logging.getLogger(__name__).info("npm README unavailable: %s", type(exc).__name__)
    else:
        await ctx.fetch(endpoint, max_bytes=PYPI_MAX_BYTES)
    if compact:
        await package_stats.companion(ctx, name, endpoint)
        if name == "npm":
            await package_stats.npm_downloads(ctx, endpoint)
        return name + "_record"
    return name


def handles(url: str) -> bool:
    """Whether an adapter may answer this address from its site's own endpoint."""
    return bool(
        hackernews.endpoint(url)
        or reddit.endpoint(url)
        or stackexchange.question(url)
        or github.target(url)
        or arxiv.paper(url)
        or rxiv.record(url)
        or huggingface.target(url)
        or registries.target(url)
        or official_urls.target(url)
        or ncbi.target(url)
        or pubchem.target(url)
        or google_files.target(url)
    )


async def fetch(ctx: FetchContext, options: ScrapeOptions) -> AdapterCapture | None:  # noqa: PLR0912 - one branch per adapter
    name: str
    if endpoint := hackernews.endpoint(ctx.url):
        await ctx.fetch(endpoint)
        name = "hackernews"
    elif endpoint := reddit.endpoint(ctx.url):
        credentials = ctx.settings.adapters.reddit
        if not credentials.client_id or not credentials.client_secret:
            return None
        name = await _reddit(ctx, endpoint)
    elif question := stackexchange.question(ctx.url):
        name = await _stack(ctx, question)
    elif target := github.target(ctx.url):
        name = await _github(ctx, target)
    elif item := arxiv.paper(ctx.url):
        name = await _arxiv(ctx, item)
    elif options.mode == "main" and not options.screenshots and (preprint := rxiv.record(ctx.url)):
        # This adapter first reads the landing page itself. A one-attempt host must
        # go straight to the ordinary reader rather than retrying a refused page.
        admission = await ctx.gate.allows(ctx.url)
        if not (admission.allowed and admission.retry_on_block and admission.fallback):
            return None
        await _rxiv(ctx, preprint)
        name = "rxiv"
    elif card := huggingface.target(ctx.url):
        if not await _huggingface(ctx, card):
            return None
        name = "huggingface"
    elif registry := registries.target(ctx.url):
        name = await _registry(ctx, registry, options)
    elif not options.screenshots and (entry := ncbi.target(ctx.url)):
        name = await ncbi.read(ctx, entry)
    elif not options.screenshots and (compound := pubchem.target(ctx.url)):
        name = await pubchem.read(ctx, compound)
    elif (
        not options.screenshots
        and (record := official_urls.target(ctx.url))
        and (options.mode == "main" or record.kind == "register")
    ):
        if not (kind := await official.read(ctx, record)):
            return None
        name = kind
    else:
        return None
    return AdapterCapture(name, ctx.url, tuple(ctx.resources))
