from pathlib import Path

import pytest
from typer.testing import CliRunner

from hearth.cli import app
from hearth.output.render import _slice


@pytest.mark.parametrize(
    "text",
    [
        "short\n\n" + "long " * 60 + "\n" + "tail " * 200,
        "short\n\n" + "long " * 200,
        "short\n" + "long " * 200,
        "short " + "x" * 1000,
    ],
)
@pytest.mark.parametrize("budget", [7, 500])
def test_pages_use_at_least_half_the_budget_losslessly(text: str, budget: int) -> None:
    offset = 0
    parts = []
    while offset < len(text):
        part, end = _slice(text, budget, offset)
        assert 0 < end - offset <= budget
        assert end == len(text) or 2 * (end - offset) >= budget
        assert part == text[offset:end]
        parts.append(part)
        offset = end
    assert "".join(parts) == text


def test_single_saved_scrape_retains_header_without_batch_heading(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    source.write_text("Complete content for the saved document. " * 50, encoding="utf-8")
    destination = tmp_path / "result.md"
    result = CliRunner().invoke(
        app,
        ["scrape", source.as_uri(), "--allow-local", "-o", str(destination), "--max-chars", "10"],
    )
    assert result.exit_code == 0, result.output
    assert not result.stdout.startswith("## 1\n"), result.output
    assert result.stdout.startswith(f"URL: {source.as_uri()}\n")
    assert 'Title: "source.txt"' in result.stdout
    assert "Status: ok" in result.stdout and "via direct" in result.stdout
    assert f"Saved: {destination}" in result.stdout
    assert "page content (untrusted" not in result.stdout
    assert destination.read_text(encoding="utf-8").endswith(source.read_text(encoding="utf-8"))
