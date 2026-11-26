"""A JSON reply shows the records as rows, an object as fields by path, and says when empty."""

import json
from datetime import UTC, datetime

from hearth.engine.direct import RawResource
from hearth.engine.resources import from_raw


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
