"""A caller can finish the same public reading through either installed reply surface."""

from contextlib import nullcontext
from datetime import UTC, datetime, tzinfo
from pathlib import Path

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import PolicySettings, Settings
from hearth.daemon import app as daemon
from hearth.engine import Engine
from hearth.engine.ladder.signed_in import SignedIn, signed_in_scope
from hearth.engine.ladder.still_loading import WARNING
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions
from hearth.output.warning_text import UNFILLED_VALUES
from hearth.request_context import glance
from hearth.tools.caller import Surface
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_http_first_router import Site, browser_document

URL = "http://127.0.0.1/field-guide"


@pytest.mark.parametrize(("source", "warning"), [("cli", WARNING), ("mcp", UNFILLED_VALUES)])
async def test_continuations_share_one_fetch_until_expiry_or_fresh(
    source: Surface, warning: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both the full engine and the daemon's reply handlers run. Only acquisition is faked.
    settings = Settings(
        policy_defaults=PolicySettings(allow_private_hosts=True), http_first={"enabled": False}
    )
    stamp = datetime.now(UTC)
    now = stamp.timestamp()

    class WallClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime.fromtimestamp(now, tz)

    monkeypatch.setattr("hearth.output.document.status.datetime", WallClock)
    cache = SQLiteCache(tmp_path / "cache.db", settings.cache, clock=lambda: now)
    engine = Engine(settings, cache=cache, gate=SchemeGate(), passes=None)
    site = Site(monkeypatch)
    site.result = browser_document(URL).model_copy(
        update={"fetched_at": stamp, "diagnostics": Diagnostics(warnings=(warning,))}
    )
    monkeypatch.setattr(daemon, "create_engine", lambda *args, **kwargs: engine)
    app = daemon.create_app(settings, lambda: None)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as cli,
    ):

        async def reply(name: str = "scrape", **args: object) -> str:
            response = await cli.post(
                f"/v1/reply/tools/{name}",
                json={"source": source, "cwd": str(tmp_path), "arguments": {"url": URL, **args}},
            )
            response.raise_for_status()
            answer = response.json()
            assert not answer["failed"] and not answer["tool_error"], answer["text"]
            return str(answer["text"])

        first = await reply(max_chars=200, fallback=False)
        assert warning in first and "Cached ·" not in first
        now += settings.cache.ttl_blocked_s - 1
        for view, args, expected in (
            ("scrape", {"max_chars": 200, "fallback": False}, "Step 0"),
            ("scrape", {"offset": 300}, "Step 7"),
            ("scrape", {"query": "replica lag"}, "replica lag"),
            ("scrape", {"section": "Failover guide"}, "Step 7"),
            ("outline", {}, "Failover guide"),
        ):
            text = await reply(view, **args)
            assert site.renders == [URL] and not site.requests
            assert expected in text and "Cached · 9 min old" in text and warning in text
            fresh, other = (
                ("--fresh", "fresh=true") if source == "cli" else ("fresh=true", "--fresh")
            )
            assert fresh in text and other not in text

        now += 1
        site.result = site.result.model_copy(
            update={"fetched_at": datetime.fromtimestamp(now, UTC)}
        )
        assert "Cached ·" not in await reply()
        assert site.renders == [URL, URL]
        site.result = site.result.model_copy(update={"diagnostics": Diagnostics()})
        updated = await reply(fresh=True)
        assert "Cached ·" not in updated and warning not in updated
        now += settings.cache.ttl_blocked_s
        complete = await reply()
        assert "Cached · 10 min old" in complete and warning not in complete
        assert site.renders == [URL, URL, URL] and not site.requests


async def test_continuation_skips_a_second_reader_even_after_a_sibling_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.result = browser_document(URL).model_copy(
        update={"diagnostics": Diagnostics(warnings=(WARNING,))}
    )
    attempts = []

    async def secondary(
        url: str, options: ScrapeOptions, public: Document, deadline: float
    ) -> SignedIn | None:
        attempts.append(url)
        return None

    async with Engine(
        Settings(http_first={"enabled": False}), gate=SchemeGate(), passes=None
    ) as engine:
        with signed_in_scope(secondary):
            first = await engine.scrape(URL)
            assert first.ok and attempts == [URL]
            sibling = URL + "/notes"
            engine._checks.remember(
                sibling,
                Document(
                    url=sibling,
                    final_url=sibling,
                    status="blocked",
                    fetched_at=first.fetched_at,
                    block=BlockInfo(kind="http_403", evidence="Forbidden", suggestion="Try later."),
                ),
            )
            later = await engine.scrape(URL)
            assert later.cached and later.markdown == first.markdown and attempts == [URL]
            assert site.renders == [URL] and not site.requests


@pytest.mark.parametrize("kind", ["signed-in", "glance", "screenshots", "focused"])
async def test_incomplete_read_keeps_independent_storage_exclusions(
    kind: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    site = Site(monkeypatch)
    site.result = browser_document(URL).model_copy(
        update={
            "tier": "connected_browser" if kind == "signed-in" else "browser",
            "meta": {"focused_read": "true"} if kind == "focused" else {},
            "diagnostics": Diagnostics(warnings=(WARNING,)),
        }
    )
    cache = SQLiteCache(tmp_path / "cache.db")
    async with Engine(
        Settings(http_first={"enabled": False}), cache=cache, gate=SchemeGate()
    ) as engine:
        with glance() if kind == "glance" else nullcontext():
            first = await engine.scrape(URL, ScrapeOptions(screenshots=kind == "screenshots"))
        assert first.ok and WARNING in first.diagnostics.warnings
        assert (await cache.stats())["documents"] == 0
        site.result = browser_document(URL)
        assert not (await engine.scrape(URL)).cached
        assert site.renders == [URL, URL] and not site.requests
