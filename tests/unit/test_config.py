from pathlib import Path

import pytest
from pydantic import ValidationError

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


def test_unknown_tuning_option_warns_once_and_keeps_values_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    expected_hash = Settings().policy_hash
    (tmp_path / "config.toml").write_text(
        '[settle]\nsampel_ms = "value-must-stay-private"\n', encoding="utf-8"
    )
    for _ in range(2):
        settings = Settings()
        assert settings.tuning_warnings() == ("Ignored unknown key 'sampel_ms' in [settle]",)
        assert settings.settle.sample_ms == 250
        assert settings.policy_hash == expected_hash
    assert caplog.text.count("Unknown tuning option") == 1
    assert "value-must-stay-private" not in caplog.text


def test_misspelled_path_restriction_still_fails_closed() -> None:
    with pytest.raises(ValidationError, match="path_prefxies"):
        Settings(
            connected_read_limits=[
                {"origin": "https://example-forum.com", "path_prefxies": ["/items"]}
            ]
        )


def test_keepalive_requires_an_explicit_boolean_and_preserves_policy_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    original = Settings()
    assert not original.connected_keepalive.enabled
    (tmp_path / "config.toml").write_text(
        "[connected_keepalive]\nenabled = true\n", encoding="utf-8"
    )
    updated = Settings()
    assert updated.connected_keepalive.enabled and updated.policy_hash == original.policy_hash
    with pytest.raises(ValidationError):
        Settings(connected_keepalive={"enabled": "yes"})
