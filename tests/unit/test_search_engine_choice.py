"""An opt-out removes an engine from dispatch, ranking, waiting, cache and health."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from hearth.answers.evidence.sources import health as evidence_health
from hearth.cache.store import SQLiteCache
from hearth.config import SearchSettings, Settings, hearth_home
from hearth.models import SearchOptions
from hearth.policy.gate import PolicyGate
from hearth.search.client import SearxngClient
from hearth.search.health import degraded
from hearth.search.output import render_search, render_search_json
from hearth.search.ranker import model_for_choice, packaged_model


def test_default_or_unrelated_exclusion_retains_model_and_legacy_hash() -> None:
    model = packaged_model()
    assert model is not None
    assert model_for_choice(model, ()) is model_for_choice(model, ("brave",)) is model
    assert model_for_choice(model, ("naver",)) is None
    default = Settings()
    assert "search" not in default.policy_inputs()
    assert Settings(search=SearchSettings(disabled_engines=())).policy_hash == default.policy_hash
    opt_out = Settings(search=SearchSettings(disabled_engines=(" Yandex ", "yandex")))
    assert opt_out.policy_inputs()["search"] == {"disabled_engines": ["yandex"]}
    assert opt_out.policy_hash != default.policy_hash


async def test_cached_search_and_script_route_follow_current_choice(tmp_path: Path) -> None:
    installed = ["one", "two", "yandex"]
    asked: list[str] = []
    config = hearth_home() / "config.toml"
    gate = PolicyGate(Settings())

    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(
                200,
                json={"engines": [{"name": name, "categories": ["general"]} for name in installed]},
            )
        engine = request.url.params["engines"]
        asked.append(engine)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": f"https://example.org/{engine}",
                        "engines": [engine],
                        "title": request.url.params["q"],
                    }
                ]
            },
        )

    cache = SQLiteCache(tmp_path / "cache.db")
    client = SearxngClient(
        SearchSettings(cjk_engines="yandex,two", min_interval_s=0),
        gate=gate,
        transport=httpx.MockTransport(backend),
        cache=cache,
    )
    try:
        original = await client.search("guide")
        assert set(asked) == set(installed)
        asked.clear()
        disabled = ("yandex",)
        config.write_text('[search]\ndisabled_engines=["yandex"]\n', encoding="utf-8")
        refused = await client.search("guide")
        assert refused.failed and "No search query was sent" in render_search(refused)
        assert not asked
        installed.remove("yandex")
        now = await client.search("guide")
        assert set(asked) == {"one", "two"} and not now.cached
        assert not degraded(now) and not now.warnings
        assert "Engine health · off by choice: yandex" in evidence_health(now)
        assert {e.name for e in now.engines} == {"one", "two"}
        assert "off by choice: yandex" in render_search(now).splitlines()[-1]
        assert json.loads(render_search_json(now))["disabled_engines"] == ["yandex"]
        asked.clear()
        hit = await client.search("guide")
        assert hit.cached and not asked and hit.disabled_engines == disabled
        batch = await client.batch_search(("検索", "한국어"), SearchOptions(deep=True))
        assert asked == ["two", "two"] and all(r.disabled_engines == disabled for r in batch)
        asked.clear()
        for engines in ("yandex", "unknown", "YANDEX"):
            refused = await client.search("guide", SearchOptions(engines=engines))
            assert refused.failed and not asked
        config.write_text("[search]\n", encoding="utf-8")
        assert (await client.search("guide")).results == original.results
    finally:
        await client.close()
        await cache.close()


async def test_straggler_majority_uses_only_eligible_engines() -> None:
    from tests.unit.test_search_stragglers import STALLED, PackagedBackend  # noqa: PLC0415

    backend = PackagedBackend({"one": 0, "two": 0, "slow": STALLED})
    client = SearxngClient(
        SearchSettings(disabled_engines=("yandex",), straggler_wait_s=0.02),
        transport=httpx.MockTransport(backend),
    )
    try:
        async with asyncio.timeout(2):
            response = await client.search("guide", SearchOptions(engines="one,two,slow,yandex"))
        assert backend.abandoned == ["slow"]
        assert "slow: slow" in render_search(response)
        assert [e.name for e in response.engines] == ["one", "two", "slow"]
    finally:
        await client.close()


async def test_a_disabled_middle_engine_leaves_the_others_in_requested_order() -> None:
    started: list[str] = []

    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            names = ("one", "two")  # SearXNG no longer lists the disabled engine
            return httpx.Response(
                200, json={"engines": [{"name": n, "categories": ["general"]} for n in names]}
            )
        started.append(request.url.params["engines"])
        return httpx.Response(200, json={"results": []})

    (hearth_home() / "config.toml").write_text(
        '[search]\ndisabled_engines=["yandex"]\n', encoding="utf-8"
    )
    client = SearxngClient(
        SearchSettings(min_interval_s=0),
        gate=PolicyGate(Settings()),
        transport=httpx.MockTransport(backend),
    )
    try:
        response = await client.search("guide", SearchOptions(engines="one,yandex,two"))
    finally:
        await client.close()
    assert started == ["one", "two"]
    assert [e.name for e in response.engines] == ["one", "two"]
    assert response.disabled_engines == ("yandex",)


@pytest.mark.parametrize("enabled", [True, False])
async def test_installed_engine_even_if_disabled_blocks_dispatch(enabled: bool) -> None:
    def backend(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/config"
        return httpx.Response(200, json={"engines": [{"name": "yandex", "enabled": enabled}]})

    client = SearxngClient(
        SearchSettings(disabled_engines=("yandex",)), transport=httpx.MockTransport(backend)
    )
    try:
        response = await client.search("!yandex guide", SearchOptions(engines="one", deep=True))
        assert response.failed and "SearXNG still lists yandex" in render_search(response)
    finally:
        await client.close()


async def test_choice_changed_during_pacing_withholds_queued_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued, resume = asyncio.Event(), asyncio.Event()

    async def wait() -> None:
        queued.set()
        await resume.wait()

    def backend(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/config", "the policy changed while this query was queued"
        return httpx.Response(
            200,
            json={
                "engines": [{"name": name, "categories": ["general"]} for name in ("one", "yandex")]
            },
        )

    gate = PolicyGate(Settings())
    client = SearxngClient(gate=gate, transport=httpx.MockTransport(backend))
    monkeypatch.setattr(client._backend, "_pace", wait)
    try:
        task = asyncio.create_task(client.search("guide"))
        await asyncio.wait_for(queued.wait(), 10)
        (hearth_home() / "config.toml").write_text(
            '[search]\ndisabled_engines = ["yandex"]\n', encoding="utf-8"
        )
        resume.set()
        reply = await asyncio.wait_for(task, 2)
        assert reply.failed and "Engine choices changed" in render_search(reply)
        assert reply.disabled_engines == ("yandex",)
    finally:
        await client.close()
