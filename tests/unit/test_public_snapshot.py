"""Check the export boundary and catch mixed-file leftovers on invented inputs."""

from importlib import import_module
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def test_destination_rejects_existing_names_and_a_link_into_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    destination = import_module("public_snapshot").destination
    link = tmp_path / "link"
    link.symlink_to(SCRIPTS, target_is_directory=True)
    with pytest.raises(ValueError, match="outside the repository"):
        destination(link / "output")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="already exists"):
        destination(dangling)
    assert destination(tmp_path / "fresh") == (tmp_path / "fresh").resolve()


def test_archive_inventory_tracks_new_registrations_and_checks_every_survivor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    root = tmp_path / "source"
    files = {
        "pyproject.toml": '[project.urls]\nRepository = "https://example.invalid/reader"\n',
        "src/hearth/registry.py": (
            'OFFER_PACKAGES = ("hearth.optional",)\n'
            'OFFER_MODULES = ("hearth.entry",)\n'
            'OFFER_MODULE_PREFIX = "hearth.daemon.optional_"\n'
        ),
        "src/hearth/config.py": "class Settings:\n    pass\n",
        "src/hearth/entry.py": 'group = CliGroup("quotes", app)\n',
        "src/hearth/optional/rows.dat": "optional records\n",
        "tests/unit/optional/test_quotes.py": "",
        "docs/evals/optional-quotes.md": "Quotes from the optional package.\n",
        "docs/BENCHMARKS.md": (
            "- **Priced travel offers.** Measurements.\n"
            "  [Quotes](evals/optional-quotes.md)\n"
            "- **Search.** [Uptime](evals/optional-uptime.md)\n"
        ),
        "docs/evals/optional-uptime.md": "An unrelated measurement.\n",
        "docs/example.md": "Sample panel\n",
    }
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    manifest = tmp_path / "paths"
    manifest.write_text("docs/example.md | Sample panel for the optional command.\n")
    inventory = import_module("snapshot_inventory").Inventory.from_tree(root, manifest)
    inventory.remove(root)
    assert not (root / "tests/unit/optional").exists()
    assert not (root / "docs/evals/optional-quotes.md").exists()
    assert (root / "docs/evals/optional-uptime.md").is_file()

    # Remove the export's source registry references just as a real projection would.
    (root / "src/hearth/registry.py").write_text("")
    (root / "docs/BENCHMARKS.md").write_text("- **Search.** [Uptime](evals/optional-uptime.md)\n")
    (root / "readme.md").write_text("The reader quotes text.\n")
    inventory.check(root)
    (root / "src/hearth/caller.py").write_text("from . import optional\n")
    (root / "renamed.bin").write_text("optional records\n")
    (root / "readme.md").write_text("Run hearth quotes. See [the panel](docs/example.md).\n")
    with pytest.raises(ValueError) as error:
        inventory.check(root)
    message = str(error.value)
    for finding in ("import of hearth.optional", "hearth quotes", "docs/example.md", "renamed.bin"):
        assert finding in message
