import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.result import ScrapeResult
from hearth.evalkit.cases import Case
from hearth.evalkit.runner import _save_capture, replay
from hearth.models import Document


def test_replay_negotiated_html_with_the_reader_that_captured_it(tmp_path: Path) -> None:
    case = Case.model_validate(
        {
            "id": "docs-http-article",
            "category": "docs",
            "url": "https://example.com/read",
            "expect": "ok",
            "needles": ["field observations"],
        }
    )
    fetched = datetime.now(UTC)
    body = (
        "<main><h1>Field guide</h1><p>"
        + "The field observations continue today. " * 12
        + "</p></main>"
    )
    raw = RawResource(
        case.url, case.url, 200, {"content-type": "text/html"}, body.encode(), fetched
    )
    saved = Document(
        url=case.url,
        final_url=case.url,
        status="ok",
        tier="direct",
        fetched_at=fetched,
        markdown="stale result",
        meta={"html_source": "http", "public_http": "true"},
    )
    _save_capture(case, ScrapeResult(saved, raw=raw), tmp_path)
    document = replay(case, tmp_path)
    assert document.tier == "direct"
    assert "field observations" in document.markdown
    assert "stale result" not in document.markdown
    manifest = tmp_path / "snapshots" / f"{case.id}.capture.json"
    old = json.loads(manifest.read_text(encoding="utf-8"))
    old["kind"] = "raw"
    manifest.write_text(json.dumps(old), encoding="utf-8")
    with pytest.raises(ValueError, match="rendered snapshot"):
        replay(case, tmp_path)


def test_replay_an_html_200_that_requested_a_wait(tmp_path: Path) -> None:
    case = Case.model_validate(
        {
            "id": "docs-slow",
            "category": "docs",
            "url": "https://example.com/slow",
            "expect": "ok",
            "needles": ["enough to read"],
        }
    )
    fetched = datetime.now(UTC)
    raw = RawResource(
        case.url, case.url, 200, {"content-type": "text/html", "retry-after": "0"}, b"", fetched
    )
    saved = Document(
        url=case.url,
        final_url=case.url,
        status="blocked",
        tier="direct",
        meta={"public_http": "true"},
        fetched_at=fetched,
    )
    _save_capture(case, ScrapeResult(saved, raw=raw), tmp_path)
    result = replay(case, tmp_path)
    assert result.status == "blocked" and result.block and result.block.kind == "rate_limited"
    assert result.meta["retry_after"] == "0" and not result.markdown
