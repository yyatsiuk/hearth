"""save_to with section writes that section, and the reply says what was written."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from hearth.cli import app
from hearth.config import PolicySettings, Settings
from hearth.output.render import render_document
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_batch_output_files import service_client

PAGE = (
    "# Guide\n\nIntro words.\n\n## Install\n\nRun the installer.\n\n"
    "## Usage\n\nCall the tool with a URL.\n"
)


async def test_daemon_saves_only_the_requested_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://example.com/guide"
    engine = FakeEngine({url: page(url, text=PAGE)})
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    target = tmp_path / "usage.md"
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        response = await client.post(
            "/v1/scrape",
            json={"cwd": str(tmp_path), "url": url, "save_to": str(target), "section": "Usage"},
        )
    assert response.status_code == 200, response.text
    written = target.read_text(encoding="utf-8")
    assert "Call the tool with a URL." in written
    assert "Run the installer." not in written and "Intro words." not in written


async def test_daemon_writes_nothing_for_an_unknown_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://example.com/guide"
    engine = FakeEngine({url: page(url, text=PAGE)})
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    target = tmp_path / "missing.md"
    async with service_client(monkeypatch, tmp_path, engine, settings) as client:
        response = await client.post(
            "/v1/scrape",
            json={"cwd": str(tmp_path), "url": url, "save_to": str(target), "section": "Nope"},
        )
    assert response.status_code == 200 and response.json()["saved_path"] is None
    assert not target.exists()


def test_saved_reply_names_the_section_and_the_size_written() -> None:
    doc = page("https://example.com/guide", text=PAGE).model_copy(
        update={"saved_path": "/tmp/hearth-example.md"}
    )
    whole = render_document(doc)
    assert f"Saved: /tmp/hearth-example.md ({len(PAGE):,} characters)" in whole
    part = render_document(doc, section="Usage")
    assert "Section 3 of 3: Guide > Usage" in part
    usage = PAGE[PAGE.index("## Usage") :]
    assert f"Saved: /tmp/hearth-example.md ({len(usage):,} characters)" in part


def test_cli_local_file_saves_only_the_requested_section(tmp_path: Path) -> None:
    source = tmp_path / "guide.md"
    source.write_text(PAGE, encoding="utf-8")
    target = tmp_path / "usage.md"
    result = CliRunner().invoke(
        app,
        ["scrape", source.as_uri(), "--allow-local", "-o", str(target), "--section", "Usage"],
    )
    assert result.exit_code == 0, result.output
    written = target.read_text(encoding="utf-8")
    assert "Call the tool with a URL." in written and "Run the installer." not in written


def test_a_paywall_warning_says_what_it_means_in_plain_words() -> None:
    doc = page("https://example.com/story", text="Teaser paragraph. " * 40)
    doc = doc.model_copy(
        update={
            "stats": doc.stats.model_copy(update={"words": 447}),
            "diagnostics": doc.diagnostics.model_copy(update={"warnings": ("possible_paywall",)}),
        }
    )
    head = render_document(doc).partition("--- page content")[0]
    assert "Warnings: possible_paywall" in head
    # Benchmark 3: every wrong answer on an unreadable page followed a preview marked `ok`.
    assert "Status: PREVIEW ONLY · " in head and "Status: ok" not in head
    assert "the article itself was not read" in head
