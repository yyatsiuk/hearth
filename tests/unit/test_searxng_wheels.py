"""Setup builds nothing from source, so each package of hearth's own SearXNG needs a ready-made
file for the Python that runs hearth. pyyaml 6.0.3 had none for 3.15, which uv fetches on a machine
without Python: search could not be installed there."""

import json
import re
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def lists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    monkeypatch.delitem(sys.modules, "searxng_wheels", raising=False)


def test_every_search_package_has_a_file_for_every_python_and_system(lists: None) -> None:
    import searxng_wheels as made  # noqa: PLC0415 - found through the fixture

    files = json.loads(made.LIST.read_text(encoding="utf-8"))
    locked = made.locked(made.LOCK.read_text(encoding="utf-8"))

    # The hashes tie the list to the lock: a new version needs scripts/searxng_wheels.py again.
    assert files.keys() == locked.keys()
    unknown = [
        name
        for package, wheels in files.items()
        for name, digest in wheels.items()
        if digest not in locked[package][1]
    ]
    assert not unknown, "run scripts/searxng_wheels.py"
    missing = [
        f"{package} for Python {python} on {system}"
        for package, wheels in files.items()
        for python in made.PYTHONS
        for system in made.SYSTEMS
        if not made.fitting(list(wheels), python, system)
    ]
    assert not missing


def test_the_pythons_that_the_project_names_are_among_them(lists: None) -> None:
    import searxng_wheels as made  # noqa: PLC0415 - found through the fixture

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    named = re.findall(r"Python :: (3\.\d+)", "\n".join(project["classifiers"]))

    assert named
    assert set(named) <= set(made.PYTHONS)
