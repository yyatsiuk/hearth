"""A JSON reply shows the records as rows, an object as fields by path, and says when empty."""

import json
from datetime import UTC, datetime
from pathlib import Path

from hearth.document_output import render_document
from hearth.engine.direct import RawResource
from hearth.engine.resources import from_raw
from hearth.output import save_document
from tests.support.fake_engine import page


def test_a_json_answer_saved_to_a_json_path_is_the_body_as_received(tmp_path: Path) -> None:
    body = '{"results":[{"id":1}],"count":1}'
    doc = page("https://api.example.test/data", text=body).model_copy(
        update={"content_type": "json"}
    )
    saved = save_document(doc, tmp_path / "x.json", [tmp_path])
    assert Path(saved).read_text() == body and json.loads(Path(saved).read_text())
    markdown = save_document(doc, tmp_path / "x.md", [tmp_path])
    assert Path(markdown).read_text().startswith("---\n")
    reply = render_document(doc.model_copy(update={"saved_path": saved}))
    assert f"Saved: {saved} ({len(body)} bytes, the JSON body as received)" in reply


def test_minified_json_counts_the_words_of_its_keys_and_values() -> None:
    body = json.dumps({"items": [{"title": "Accurate structure prediction", "n": 1}]})
    raw = RawResource(
        "https://api.example.test/w",
        "https://api.example.test/w",
        200,
        {"content-type": "application/json"},
        body.replace(" ", "").encode(),
        datetime.now(UTC),
    )
    document = from_raw(raw)
    assert document is not None and document.stats.words == 5
