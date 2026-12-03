"""Hugging Face cards from the Hub API: synthetic payloads in the documented shapes."""

import json
import time
from datetime import UTC, datetime

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.adapters import huggingface
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.adapters.huggingface import Card
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.models import ScrapeOptions
from hearth.output.sections import sections
from tests.support.engine_defaults import SchemeGate

MODEL = {
    "id": "acme/tiny-reranker",
    "author": "acme",
    "pipeline_tag": "text-ranking",
    "library_name": "sentence-transformers",
    "lastModified": "2026-05-19T13:58:35.000Z",
    "downloads": 11710,
    "likes": 12,
    "gated": False,
    "tags": [
        "sentence-transformers",
        "safetensors",
        "cross-encoder",
        "text-ranking",
        "en",
        "arxiv:1908.10084",
        "dataset:acme/pairs",
        "base_model:acme/tiny-encoder",
        "license:apache-2.0",
        "region:us",
    ],
    "cardData": {"license": "apache-2.0", "language": ["en"], "base_model": "acme/tiny-encoder"},
    "safetensors": {"parameters": {"F32": 16797440}, "total": 16797440},
    "siblings": [{"rfilename": "README.md"}, {"rfilename": "model.safetensors"}],
}

MODEL_README = """---
license: apache-2.0
language:
- en
---

![Acme](assets/banner.png)

# tiny-reranker

A small cross-encoder. See the [training script](train.py).

## Evaluation

![Model benchmarks](assets/benchmarks.png)

## Usage

[![Open In Colab](https://colab.example/badge.svg)](https://colab.example/run)

```python
# Step 1: load
model = CrossEncoder("acme/tiny-reranker")
```
"""

DATASET = {
    "id": "acme/hard-queries",
    "author": "acme",
    "lastModified": "2026-11-07T19:08:12.000Z",
    "downloads": 28119,
    "likes": 81,
    "gated": "manual",
    "tags": [
        "task_categories:text-retrieval",
        "language:en",
        "license:cc-by-4.0",
        "size_categories:1M<n<10M",
        "format:parquet",
        "modality:text",
        "library:datasets",
        "arxiv:2407.12883",
        "region:us",
        "biology",
    ],
    "cardData": {"license": ["cc-by-4.0"], "language": "en"},
    "description": "A viewer summary that repeats the card.",
}


def _raw(url: str, body: bytes) -> RawResource:
    return RawResource(url, url, 200, {}, body, datetime.now(UTC))


def _parse(card: Card, payload: dict[str, object], readme: str | None) -> str:
    resources = [_raw(card.api_url, json.dumps(payload).encode())]
    if readme is not None:
        resources.append(_raw(card.readme_url, readme.encode()))
    capture = AdapterCapture("huggingface", card.page_url, tuple(resources))
    return capture.parse(ScrapeOptions()).markdown


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://huggingface.co/acme/tiny-reranker", Card("model", "acme/tiny-reranker")),
        ("https://huggingface.co/acme/tiny-reranker/", Card("model", "acme/tiny-reranker")),
        ("https://huggingface.co/datasets/acme/hard-queries", Card("dataset", "acme/hard-queries")),
        # Other views of a repository, and the rest of the site, stay with the browser.
        ("https://huggingface.co/acme/tiny-reranker/tree/main", None),
        ("https://huggingface.co/acme/tiny-reranker/commit/5eae30d", None),
        ("https://huggingface.co/datasets/acme/hard-queries/viewer", None),
        ("https://huggingface.co/blog/some-post", None),
        ("https://huggingface.co/docs/hub", None),
        ("https://huggingface.co/spaces/acme/demo", None),
        ("https://huggingface.co/acme", None),
        ("https://huggingface.co/../tiny-reranker", None),
        ("https://huggingface.co/acme/.hidden", None),
        ("https://example.com/acme/tiny-reranker", None),
    ],
)
def test_card_urls_name_one_repository(url: str, expected: Card | None) -> None:
    assert huggingface.target(url) == expected


def test_model_card_states_licence_tags_and_the_readme() -> None:
    card = Card("model", "acme/tiny-reranker")
    assert card.api_url == "https://huggingface.co/api/models/acme/tiny-reranker"
    assert card.readme_url == "https://huggingface.co/acme/tiny-reranker/raw/main/README.md"

    markdown = _parse(card, MODEL, MODEL_README)

    assert markdown.startswith("# acme/tiny-reranker\n")
    assert (
        "Model · text-ranking · sentence-transformers · updated 2026-05-19 · "
        "11,710 downloads last month · 12 likes"
    ) in markdown
    # The rendered page keeps these inside buttons, which the reader drops as controls.
    assert "License: apache-2.0" in markdown
    assert "Papers: [arXiv:1908.10084](https://arxiv.org/abs/1908.10084)" in markdown
    assert "Base model: acme/tiny-encoder" in markdown
    assert "Trained on: acme/pairs" in markdown
    assert "Parameters: 16,797,440 (safetensors)" in markdown
    assert "Tags: safetensors, cross-encoder" in markdown
    # Front matter is already stated above; machine tags are not repeated as tags.
    assert "---" not in markdown and "region:us" not in markdown
    assert "[training script](https://huggingface.co/acme/tiny-reranker/resolve/main/train.py)" in (
        markdown
    )
    # A section whose body is one image says so; a linked badge stays out.
    assert "## Evaluation\n\n[Image: Model benchmarks]\n\n## Usage" in markdown
    assert "Colab" not in markdown
    assert [s.title for s in sections(markdown)] == [
        "acme/tiny-reranker",
        "tiny-reranker",
        "Evaluation",
        "Usage",
    ]


def test_dataset_card_states_licence_and_has_no_viewer_rows() -> None:
    card = Card("dataset", "acme/hard-queries")
    assert card.api_url == "https://huggingface.co/api/datasets/acme/hard-queries"
    assert card.readme_url == (
        "https://huggingface.co/datasets/acme/hard-queries/raw/main/README.md"
    )

    markdown = _parse(card, DATASET, "# Hard queries\n\nQueries that need reasoning.\n")

    assert "Dataset · updated 2026-11-07 · 28,119 downloads last month · 81 likes" in markdown
    assert "License: cc-by-4.0" in markdown
    assert "Access: gated (manual approval)" in markdown
    assert "Tasks: text-retrieval" in markdown
    assert "Size: 1M<n<10M" in markdown
    assert "Formats: parquet" in markdown
    assert "Papers: [arXiv:2407.12883](https://arxiv.org/abs/2407.12883)" in markdown
    assert "Tags: biology" in markdown
    assert "viewer summary" not in markdown
    assert markdown.endswith("# Hard queries\n\nQueries that need reasoning.")


def test_repository_without_a_readme_still_has_its_metadata() -> None:
    markdown = _parse(Card("model", "acme/tiny-reranker"), MODEL, None)

    assert "License: apache-2.0" in markdown
    assert "This repository has no README card." in markdown


def test_card_payload_without_an_id_is_rejected() -> None:
    with pytest.raises(ValueError):
        _parse(Card("model", "acme/tiny-reranker"), {"error": "Repository not found"}, None)


@pytest.mark.parametrize(
    ("api", "readme", "resources"),
    [
        ((200, MODEL), (200, MODEL_README), 2),
        # No README: the metadata alone is still the card.
        ((200, MODEL), (404, "Entry not found"), 1),
        # A gated repository refuses its files, a renamed or private one its API, and an
        # answer that is not a repository is not a card: the browser reads the page.
        ((200, MODEL), (401, "Access restricted"), None),
        ((404, {"error": "Repository not found"}), (200, MODEL_README), None),
        ((200, {"error": "unexpected"}), (200, MODEL_README), None),
        ((200, {**MODEL, "tags": None, "siblings": None, "lastModified": None}), (200, "# x"), 2),
    ],
)
async def test_card_fetch_falls_back_to_the_browser_when_the_hub_does_not_serve_it(
    api: tuple[int, dict[str, object]], readme: tuple[int, str], resources: int | None
) -> None:
    card = Card("model", "acme/tiny-reranker")

    def handle(request: httpx.Request) -> httpx.Response:
        if str(request.url) == card.api_url:
            return httpx.Response(api[0], json=api[1])
        assert str(request.url) == card.readme_url
        return httpx.Response(readme[0], text=readme[1])

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(handle)) as direct:
        ctx = FetchContext(
            card.page_url, direct, SchemeGate(), _no_browser, Settings(), time.monotonic() + 10
        )
        capture = await fetch(ctx, ScrapeOptions())

    if resources is None:
        assert capture is None
    else:
        assert capture is not None and capture.name == "huggingface"
        assert len(capture.resources) == resources
        assert "License: apache-2.0" in capture.parse(ScrapeOptions()).markdown


async def _no_browser(url: str) -> RawResource:
    raise AssertionError("No browser requests")
