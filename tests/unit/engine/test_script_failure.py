"""The browser's JavaScript exceptions have different next steps from transport errors."""

import pytest

from hearth.engine.ladder import outcomes
from hearth.output.render import render_document


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("Page.evaluate: TypeError: t.offset is not a function", "script_error"),
        ("Frame.evaluate: ReferenceError: timeout is not defined", "script_error"),
        ("Page.evaluate: Target page, context or browser has been closed", "network"),
        ("Page.goto: net::ERR_NAME_NOT_RESOLVED", "dns"),
    ],
)
def test_read_error_names_the_cause(message: str, kind: str) -> None:
    doc = outcomes.error("https://example.org/guide", message)
    reply = render_document(doc)
    assert f"ERROR ({kind})" in reply
    if kind == "script_error":
        assert message in reply and "another source" in reply
        assert "network connection" not in reply
