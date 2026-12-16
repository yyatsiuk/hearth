"""Browser recovery is on by default, and the fingerprint is still the one older code takes.

A hearth process started before the default changed (an MCP server lives as long as its
session) fingerprints `[browser_recovery]` with `enabled = false` when nothing sets it. If
the updated code fingerprinted the new default, every such session would take the daemon
for a foreign one (AGENTS.md traps, 2026-11-18).
"""

from typing import Any

import pytest

from hearth.config import Settings, paths
from hearth.config.policy_files import policy_token

# The section exactly as the code before browser recovery defaulted to on dumps it with nothing set.
OLD_DEFAULTS: dict[str, Any] = {"enabled": False, "timeout_s": 40.0, "profile": "fresh"}


def legacy_hash(settings: Settings, **section: Any) -> str:
    """The fingerprint the old code takes: the same inputs with its own section dump."""
    return policy_token({**settings.policy_inputs(), "browser_recovery": OLD_DEFAULTS | section})


def write_config(text: str) -> None:
    (paths().home / "config.toml").write_text(text, encoding="utf-8")


def test_unset_section_is_on_and_hashes_as_old_code(monkeypatch):
    monkeypatch.delenv("HEARTH_BROWSER_RECOVERY__ENABLED", raising=False)
    settings = Settings()
    assert settings.browser_recovery.enabled is True
    assert settings.policy_inputs()["browser_recovery"] == OLD_DEFAULTS
    assert settings.policy_hash == legacy_hash(settings)


@pytest.mark.parametrize(
    "text", ["", "[browser_recovery]\n", "[browser_recovery]\nprofile = 'fresh'\n"]
)
def test_config_without_enabled_hashes_as_old_code(monkeypatch, text):
    monkeypatch.delenv("HEARTH_BROWSER_RECOVERY__ENABLED", raising=False)
    write_config(text)
    settings = Settings()
    assert settings.browser_recovery.enabled is True
    assert settings.policy_hash == legacy_hash(settings)


def test_other_fields_still_count_while_enabled_is_unset(monkeypatch):
    monkeypatch.delenv("HEARTH_BROWSER_RECOVERY__ENABLED", raising=False)
    write_config("[browser_recovery]\ntimeout_s = 30\n")
    settings = Settings()
    assert settings.browser_recovery.enabled is True
    assert settings.policy_hash == legacy_hash(settings, timeout_s=30.0)
    assert settings.policy_hash != legacy_hash(settings)


@pytest.mark.parametrize("enabled", [True, False])
def test_stated_value_in_config_hashes_as_old_code(monkeypatch, enabled):
    monkeypatch.delenv("HEARTH_BROWSER_RECOVERY__ENABLED", raising=False)
    write_config(f"[browser_recovery]\nenabled = {str(enabled).lower()}\n")
    settings = Settings()
    assert settings.browser_recovery.enabled is enabled
    assert settings.policy_hash == legacy_hash(settings, enabled=enabled)


@pytest.mark.parametrize("enabled", [True, False])
def test_stated_value_in_environment_hashes_as_old_code(monkeypatch, enabled):
    monkeypatch.setenv("HEARTH_BROWSER_RECOVERY__ENABLED", str(enabled).lower())
    settings = Settings()
    assert settings.browser_recovery.enabled is enabled
    assert settings.policy_hash == legacy_hash(settings, enabled=enabled)


def test_constructor_value_hashes_as_old_code(monkeypatch):
    monkeypatch.delenv("HEARTH_BROWSER_RECOVERY__ENABLED", raising=False)
    on = Settings(browser_recovery={"enabled": True})
    assert on.policy_hash == legacy_hash(on, enabled=True)
    assert on.policy_hash != Settings().policy_hash


def test_turning_it_off_keeps_the_fingerprint_of_the_default(monkeypatch):
    # Old code cannot tell the two apart, so neither can the fingerprint. The daemon reads a
    # changed config.toml before its next read instead (test_recovery_revocation).
    monkeypatch.delenv("HEARTH_BROWSER_RECOVERY__ENABLED", raising=False)
    default = Settings()
    write_config("[browser_recovery]\nenabled = false\n")
    off = Settings()
    assert default.browser_recovery.enabled and not off.browser_recovery.enabled
    assert off.policy_hash == default.policy_hash
