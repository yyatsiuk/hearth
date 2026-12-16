"""The benchmark 3 home turns fallback off and only prints the browser command."""

import json
import tomllib
from pathlib import Path

import pytest
from evals.capability import b3_setup, container_lease
from evals.capability.b3_setup import CHROME, HOME, access_command, write_home
from evals.capability.runtime import load_pins

from hearth.config import Settings
from hearth.tools.sets import CORE_TOOLS


def test_home_disables_fallback_and_leaves_policy_outside(tmp_path: Path) -> None:
    write_home(tmp_path / "home")
    text = (tmp_path / "home" / "config.toml").read_text(encoding="utf-8")
    assert "enabled = false" in text
    assert "fallback" in text
    assert "min_interval_s = 21" in text
    assert 'searxng_url = "http://127.0.0.1:18182"' in text
    assert not (tmp_path / "home" / "policy.toml").exists()


def test_refuses_the_owner_hearth_directory() -> None:
    with pytest.raises(ValueError, match=r"~/\.hearth"):
        write_home(Path.home() / ".hearth" / "capability-b3")


def test_access_command_names_the_bench_home_and_chrome_dir() -> None:
    command = access_command(Path("/bench/runtime/.venv/bin/hearth"), HOME, CHROME)
    assert "browser access on" in command
    assert "--chrome-user-data-dir" in command
    assert "Library/Application Support/Google/Chrome" in command
    assert str(HOME) in command
    assert "HEARTH_HOME=" in command


def test_the_bench_home_keeps_unlock_listed_with_no_alert(tmp_path: Path) -> None:
    # Arms run hearth as shipped, so the core set keeps `unlock`. Nobody passes a check during an
    # unattended run: a call waits about 75 s and says the window is still waiting, and the
    # run's daemon stop closes the window. The alert's sound stays off on the owner's Mac.
    write_home(tmp_path / "home")
    settings = Settings.model_validate(
        tomllib.loads((tmp_path / "home" / "config.toml").read_text(encoding="utf-8"))
    )
    assert settings.mcp.tools == "core" and "unlock" in CORE_TOOLS
    assert settings.unlock.notify is False


def test_browser_images_are_pinned_by_id_and_reach_the_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tags = {
        "capbench-claude-wigolo:0.3.6": "sha256:" + "a" * 64,
        "capbench-claude-playwright:0.0.86": "sha256:" + "b" * 64,
        "capbench-claude-tavily:0.2.22": "sha256:" + "d" * 64,
        "capbench-claude-pagesift:1.8.1": "sha256:" + "e" * 64,
    }

    def inspect(*args: str) -> str:
        assert args == ("image", "inspect", args[2], "--format", "{{.Id}}")
        return tags[args[2]]

    monkeypatch.setattr(container_lease, "local_docker", lambda: None)
    monkeypatch.setattr(container_lease, "docker", inspect)
    pin = {"codex_model": "model", "codex_effort": "low", "image": "sha256:" + "c" * 64}
    (tmp_path / "pin.json").write_text(json.dumps(pin), encoding="utf-8")
    b3_setup.pin_images(tmp_path)
    pins = load_pins(tmp_path)
    assert pins.image == pin["image"]
    images = (pins.wigolo_image, pins.playwright_image, pins.tavily_image, pins.pagesift_image)
    assert images == tuple(tags.values())
