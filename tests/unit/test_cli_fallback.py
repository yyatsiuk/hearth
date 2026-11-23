import pytest
from typer.testing import CliRunner

from hearth import cli
from hearth.daemon.reply_protocol import Reply, ReplyCall


@pytest.mark.parametrize(
    ("flags", "expected"), [([], None), (["--no-fallback"], False), (["--fallback"], True)]
)
@pytest.mark.parametrize("command", ["scrape", "batch-scrape"])
def test_paid_fallback_can_be_switched_per_command(
    monkeypatch: pytest.MonkeyPatch, command: str, flags: list[str], expected: bool | None
) -> None:
    sent: list[ReplyCall] = []

    async def request(name: str, call: ReplyCall) -> Reply:
        assert name == command.replace("-", "_")
        sent.append(call)
        return Reply(text="fixture")

    monkeypatch.setattr(cli, "reply_once", request)
    result = CliRunner().invoke(cli.app, [command, "https://example.com/", *flags])
    assert result.exit_code == 0, result.output
    assert sent[0].arguments["fallback"] is expected
