from pathlib import Path

import pytest

from hearth.config import Settings, paths


def test_toml_then_environment_override_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        """
[browser]
mode = "headless"
max_tabs = 2

[[policy]]
host = "example-forum.com"
deny_subdomains = ["api", "trpc"]
min_interval_s = 10
max_concurrency = 1
retry_on_block = false
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("HEARTH_BROWSER__MAX_TABS", "6")

    settings = Settings()

    assert settings.browser.mode == "headless"
    assert settings.browser.max_tabs == 6
    assert settings.policy[0].host == "example-forum.com"
    assert settings.policy[0].deny_subdomains == ("api", "trpc")
    assert settings.policy[0].retry_on_block is False


def test_all_runtime_paths_live_under_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    monkeypatch.delenv("HEARTH_EVALS_DIR", raising=False)
    layout = paths()
    for path in (layout.cache_db, layout.log_file, layout.out_dir, layout.evals):
        assert tmp_path in path.parents
