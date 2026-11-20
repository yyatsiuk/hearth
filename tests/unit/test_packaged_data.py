"""Data-only upgrades seen by a running reader and the daemon's search endpoint."""

from functools import partial
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from hearth.config import Settings
from hearth.daemon import __main__ as daemon
from hearth.engine import Engine, ad_hosts
from hearth.search import SearxngClient, ranker
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.unit.test_search_ranker import model, stump


async def test_a_running_reader_uses_the_current_ad_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ad_hosts, "files", lambda package: tmp_path)
    path = tmp_path / "ad_hosts.txt"
    path.write_text("ads-a.example\n")
    async with Engine(Settings(), cache=NullCache(), gate=SchemeGate()) as reader:
        assert reader.ad_hosts == {"ads-a.example"}
        path.write_text("ads-b.example\n")
        assert reader.ad_hosts == {"ads-b.example"}


def test_a_running_daemon_reranks_with_the_replaced_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def backend(request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        results = [
            {
                "url": f"https://example.com/{title}",
                "title": title,
                "engines": [engine],
                "positions": [i],
            }
            for i, title in enumerate(("orbit", "moss"), start=1)
        ]
        return httpx.Response(200, json={"results": results})

    path = tmp_path / "ranker.json"
    monkeypatch.setattr(ranker, "MODEL_FILE", str(path))
    monkeypatch.setattr(
        "hearth.daemon.app.SearxngClient",
        partial(SearxngClient, transport=httpx.MockTransport(backend)),
    )
    body = {
        "cwd": str(tmp_path),
        "query": "orbit",
        "fresh": True,
        "options": {"engines": "yahoo,yandex,naver"},
    }
    settings = Settings(search={"min_interval_s": 0})
    ranker.packaged_model.cache_clear()
    try:
        with TestClient(daemon.create_app(settings, lambda: None)) as client:
            for first, score in (("orbit", 1.0), ("moss", 0.0)):
                tree = stump(0, 0.5, left=1.0 - score, right=score, missing_left=True)
                replacement = path.with_suffix(".new")
                replacement.write_text(
                    model(tree, features=("lex:title",)).payload.model_dump_json()
                )
                replacement.replace(path)
                reply = client.post("/v1/search", json=body)
                assert reply.status_code == 200, reply.text
                assert reply.json()["results"][0]["title"] == first
    finally:
        ranker.packaged_model.cache_clear()
