import json
from pathlib import Path

import pytest

from hearth.config import BrowserSettings, SettleSettings
from hearth.engine.browser import hidden_launch_args
from hearth.engine.documents import from_snapshot
from hearth.engine.settle import Sample, SettleState, advance
from hearth.engine.snapshot import PageSnapshot, decode_snapshot
from hearth.models import ScrapeOptions


def test_real_recorded_fixture_decodes_without_losing_hidden_content() -> None:
    raw = json.loads(Path("tests/fixtures/own-article-cdp.json").read_text())
    snapshot = decode_snapshot(raw, url="https://fixture.invalid/article")
    doc = from_snapshot(snapshot, ScrapeOptions())
    assert "| alpha | 42 |" in doc.markdown
    assert "A hidden detail survives." in doc.markdown
    assert "A hidden tab survives." in doc.markdown
    assert "```python\nx = 1\n  y = 2\n```" in doc.markdown
    assert "[Next page](https://fixture.invalid/next)" in doc.markdown


def test_hidden_launch_is_honest() -> None:
    args = hidden_launch_args(Path("/profiles/hearth-test"), BrowserSettings())
    assert "--enable-automation" in args
    assert not any(
        x.startswith(("--user-agent", "--disable-blink-features", "--headless")) for x in args
    )


def test_settle_waits_for_growth_and_bounds_interstitials() -> None:
    settings = SettleSettings()
    state = SettleState()
    for length, elapsed in [(197, 0), (197, 0.25), (1286, 0.5), (1286, 0.75)]:
        state = advance(state, Sample(length, "complete", False, elapsed), settings)
        assert not state.done
    assert advance(state, Sample(1286, "complete", False, 1), settings).done
    state = SettleState()
    for elapsed in (0, 1, 8, 14.9):
        state = advance(state, Sample(30, "complete", True, elapsed), settings)
        assert not state.done
    assert advance(state, Sample(30, "complete", True, 15), settings).done
    assert advance(SettleState(), Sample(0, "loading", False, 8), settings).done


def test_decode_rare_arrays_frames_and_roundtrip(tmp_path: Path) -> None:
    raw = {
        "strings": [
            "",
            "#document",
            "HTML",
            "IFRAME",
            "#text",
            "hello",
            "open",
            "https://example.com/frame",
            "INPUT",
            "type",
            "checkbox",
        ],
        "documents": [
            {
                "documentURL": 0,
                "title": 0,
                "nodes": {
                    "parentIndex": [-1, 0, 1, 1],
                    "nodeType": [9, 1, 1, 1],
                    "nodeName": [1, 2, 3, 8],
                    "nodeValue": [0, 0, 0, 0],
                    "attributes": [[], [], [], [9, 10]],
                    "contentDocumentIndex": {"index": [2], "value": [1]},
                    "inputChecked": {"index": [3]},
                },
                "layout": {
                    "nodeIndex": [1],
                    "styles": [[0]],
                    "bounds": [[0, 0, 800, 600]],
                    "text": [0],
                },
            },
            {
                "documentURL": 7,
                "title": 0,
                "nodes": {
                    "parentIndex": [-1, 0],
                    "nodeType": [9, 3],
                    "nodeName": [1, 4],
                    "nodeValue": [0, 5],
                    "attributes": [[], []],
                    "shadowRootType": {"index": [1], "value": [6]},
                },
                "layout": {
                    "nodeIndex": [1],
                    "styles": [[]],
                    "bounds": [[0, 0, 50, 20]],
                    "text": [5],
                },
            },
        ],
    }
    snap = decode_snapshot(raw, url="https://example.com", http_status=200)
    html = snap.root.children[0]
    frame = html.children[0].children[0]
    assert frame.frame_url == "https://example.com/frame"
    assert frame.children[0].text == "hello"
    assert frame.children[0].shadow_root
    assert html.children[1].attrs["checked"] == ""
    assert html.children[1].rect is None
    with pytest.raises(TypeError):
        html.attrs["x"] = "y"
    file = tmp_path / "snapshot.json.zst"
    snap.save(file)
    assert PageSnapshot.load(file) == snap
