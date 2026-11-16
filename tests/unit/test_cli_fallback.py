from datetime import UTC, datetime
from typing import Any

import pytest
from typer.testing import CliRunner

from hearth import cli
from hearth.models import Document


@pytest.mark.parametrize(
    ("flags", "expected"), [([], None), (["--no-fallback"], False), (["--fallback"], True)]
)
@pytest.mark.parametrize("command", ["scrape", "batch-scrape"])
def test_paid_fallback_can_be_switched_per_command(
    monkeypatch: pytest.MonkeyPatch, command: str, flags: list[str], expected: bool | None
) -> None:
    sent: list[Any] = []
    document = Document(
        url="https://example.com/",
        final_url="https://example.com/",
        status="ok",
        fetched_at=datetime.now(UTC),
    ).model_dump(mode="json")

    def request(method: str, path: str, body: Any) -> object:
        sent.append(body)
        return document if path == "/v1/scrape" else [document]

    monkeypatch.setattr(cli, "request_sync", request)
    result = CliRunner().invoke(cli.app, [command, "https://example.com/", *flags])
    assert result.exit_code == 0, result.output
    assert sent[0].options.fallback is expected
