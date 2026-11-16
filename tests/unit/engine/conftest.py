from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_engine_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
