import json
from pathlib import Path

import httpx
import pytest
from evals.tools import engine_measure
from evals.tools.multilingual_search import known_rank
from evals.tools.search_eval import first_hit


def test_a_bare_domain_is_not_a_hit_unless_the_case_accepts_the_front_page() -> None:
    urls = ["https://example.org/x", "https://github.com/", "https://github.com/pallets/flask"]
    assert first_hit(urls, ["github.com"]) == 3
    assert first_hit(urls, ["github.com"], root_ok=True) == 2
    assert first_hit(["https://github.com/?tab=repositories"], ["github.com"]) == 1
    assert first_hit(["https://serde.rs"], ["serde.rs"]) is None


def test_multilingual_known_item_retains_the_position_of_the_matching_subject() -> None:
    case = {"expect": ["museum.example"], "words": ["ceramic"]}
    rows = [
        {"url": "https://museum.example/shop", "title": "Textiles"},
        {"url": "https://other.example/ceramic", "title": "Ceramics"},
        {"url": "https://museum.example/exhibits/12", "title": "Ceramics"},
    ]
    assert known_rank(case, rows) == 3


def test_measurement_retires_a_blocked_engine_across_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = []

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(200, json={"engines": [{"name": "a"}, {"name": "b"}]})
        sent.append((request.url.params["engines"], request.url.params["language"]))
        return httpx.Response(200, json={"results": [], "unresponsive_engines": [["a", "CAPTCHA"]]})

    client = httpx.Client
    monkeypatch.setattr(
        engine_measure.httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(serve), **kwargs),
    )
    journal = tmp_path / "answers.jsonl"
    # A previous collector stopped between reserving b and saving its answer.
    journal.write_text(
        json.dumps({"id": "earlier", "requested": ["b"], "at": 0}) + "\n", encoding="utf-8"
    )
    cases = [{"id": "one", "query": "降水"}, {"id": "two", "query": "風速"}]
    for _ in range(2):
        engine_measure.observe("http://localhost:9999", cases, ["a", "b"], journal)
    assert sent == [("a", "all")]
    assert json.loads(journal.read_text(encoding="utf-8").splitlines()[-1])["stop"] == ["a"]
