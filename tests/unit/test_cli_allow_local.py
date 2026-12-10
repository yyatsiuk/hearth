"""Local file permission and private network refusals at the CLI."""

import json

import pytest
from typer.testing import CliRunner

from hearth.cli import app
from hearth.engine.ladder.outcomes import error
from hearth.models import Document
from hearth.tools.requests import ScrapeRequest
from tests.support.reply_service import installed_replies


def test_allow_local_help_names_the_file_scheme_and_private_host_setting() -> None:
    # Rich treats TERM=dumb as 80 columns and ellipsizes this setting name.
    result = CliRunner().invoke(
        app,
        ["scrape", "--help"],
        env={"COLUMNS": "160", "TERM": "xterm-256color"},
    )
    assert result.exit_code == 0
    assert "file://" in result.stdout and "policy_defaults.allow_private_hosts" in result.stdout


@pytest.mark.parametrize("allow_local", [False, True])
@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize(
    ("reason", "private"),
    [("Private or non-public address", True), ("DNS resolution failed", False)],
)
def test_allow_local_hint_on_a_private_address_refusal(
    monkeypatch: pytest.MonkeyPatch, allow_local: bool, as_json: bool, reason: str, private: bool
) -> None:
    url = "http://127.0.0.1/"
    document = error(url, reason)

    async def refused(request: ScrapeRequest) -> Document:
        assert request.url == url
        return document

    installed_replies(monkeypatch, scrape=refused)
    flags = (["--allow-local"] if allow_local else []) + (["--json"] if as_json else [])
    result = CliRunner().invoke(app, ["scrape", url, *flags])
    assert result.exit_code == 1 and result.stderr == ""
    hint = "--allow-local only applies to file:// URLs."
    assert document.block is not None
    expected = document.block.suggestion
    if private:
        assert document.block.kind == "private_address"
        assert "policy_defaults.allow_private_hosts" in expected
    if allow_local and private:
        expected = f"{hint} {expected}"
    if as_json:
        body = json.loads(result.stdout)
        original = document.model_dump(mode="json")
        original["block"]["suggestion"] = expected
        assert body == original
    else:
        assert expected in result.stdout
        assert (hint in result.stdout) == (hint in expected)
