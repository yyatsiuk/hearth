"""Benchmark 3 image variants stay pinned to benchmark 1's image and exact package versions."""

from pathlib import Path

from evals.capability.containers import SHELL_TAG

HERE = Path(__file__).resolve().parents[2] / "evals" / "capability"


def _text(name: str) -> str:
    return (HERE / name).read_text()


def test_wigolo_image_pins_version_and_leaves_evasion_off():
    text = _text("Dockerfile.wigolo")
    assert text.startswith(f"FROM {SHELL_TAG}\n")
    assert "wigolo@0.3.6" in text
    assert "playwright@1.60.0" in text
    assert "WIGOLO_STEALTH=off" in text
    assert "WIGOLO_TLS_TIER=off" in text
    assert "--omit=optional" in text
    assert "WIGOLO_STEALTH=auto" not in text
    assert "WIGOLO_TLS_TIER=on" not in text
    assert "WIGOLO_STEALTH_DRIVER" not in text
    assert "patchright" not in text
    assert text.strip().endswith("USER node")


def test_playwright_image_pins_mcp_and_its_chromium():
    text = _text("Dockerfile.playwright")
    assert text.startswith(f"FROM {SHELL_TAG}\n")
    assert "@playwright/mcp@0.0.86" in text
    assert "playwright@1.66.0-alpha-2026-11-18" in text
    assert "install --with-deps chromium" in text
    assert "WIGOLO_" not in text
    assert text.strip().endswith("USER node")
