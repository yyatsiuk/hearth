"""Operator diagnostics. No profile inspection and no quota reservations."""

import logging
import sqlite3
import sys
from typing import Any

from hearth.config import Settings
from hearth.config.connected_browser.limits import CHECK_LIMIT_STEP, ProductPages
from hearth.config.daemon_paths import DaemonPaths, paths
from hearth.connected_browser import clicks, lease, presence, quota
from hearth.connected_browser.install import (
    extension_dir,
    installation_state,
    other_store_host,
    predates_keepalive,
    stage_path,
)
from hearth.connected_browser.updates import FILTER_UPDATE, UNCONFIRMED, unconfirmed

logger = logging.getLogger(__name__)
MODES = (
    "Hearth uses per-site grants by default. To let agents read unprotected sites in your "
    "Chrome, run hearth browser access on."
)
INSTALL = "Run hearth browser install."
LOAD = "In chrome://extensions, enable Developer mode and Load unpacked from the printed directory."
# The window connects when it opens. When it cannot, it says why and shows what to click.
CONNECT = "Open Hearth from Chrome's extensions menu. It connects or shows what to do."
ALLOW = "Open Hearth from Chrome's extensions menu and allow the site there."

UNSUPPORTED = "Reads through your own Chrome are not available on Windows."


def connect_step() -> str:
    return UNSUPPORTED if sys.platform == "win32" else CONNECT


def setup_step(stage: str, *, connected: bool = False) -> str:
    if sys.platform == "win32":
        return UNSUPPORTED
    if connected:
        return ALLOW
    if stage != "staged":
        return f"{INSTALL} {LOAD} {CONNECT}"
    return f"{CONNECT} Missing Hearth in the Extensions menu? {LOAD}"


def configured_origins(settings: Settings) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                *settings.connected_browser.login_fallback_origins,
                *settings.connected_check_fallback.origins,
                *(rule.origin for rule in settings.connected_limits),
            }
        )
    )


def decided(settings: Settings) -> bool:
    """The person set this up, for every site or for some, or turned it off."""
    return "enabled" in settings.connected_any_site.model_fields_set or bool(
        configured_origins(settings)
    )


KEPT = "Kept connected by [connected_keepalive] while Chrome runs."
OPT_IN = "In Hearth's window in Chrome, open Settings and enable Connect when Chrome starts."
OLD_BUILD = (
    "The previous extension build predates keepalive. "
    "Restart Chrome once to load the staged update."
)


def keepalive_detail(settings: Settings, state: dict[str, object], stage: str) -> str:
    if not settings.connected_keepalive.enabled:
        return ""
    if state.get("kept"):
        return KEPT
    if stage != "staged":
        return "Keepalive needs the browser bridge. " + INSTALL
    if predates_keepalive(extension_dir(stage_path(paths())) / "manifest.json"):
        return "The installed extension predates keepalive. " + INSTALL
    if state["connected"]:
        return (
            "Keepalive needs startup opt-in. " + OPT_IN
            if state.get("profile_startup") is False
            else "Waiting for the extension to confirm keepalive support and load the staged build."
        )
    return _disconnected_detail(settings)


def _disconnected_detail(settings: Settings) -> str:
    directory = stage_path(paths())
    mode = "Any-site mode" if settings.connected_any_site.enabled else "Keepalive"
    instance = presence.chrome_instance(directory)
    if instance == "":
        return f"{mode} is on. Chrome is not running for the registered browser. Start Chrome."
    observed = presence.observation(directory, instance)
    if observed == "paused" or lease.cli_paused():
        return f"{mode} paused. The owner disconnected. " + CONNECT
    if (directory / "before-keepalive").is_file():
        return (
            "Any-site mode needs the staged extension update. Restart Chrome once."
            if settings.connected_any_site.enabled
            else OLD_BUILD
        )
    if observed == "install_startup" and not (
        settings.connected_startup.enabled or settings.connected_any_site.enabled
    ):
        return "Keepalive needs startup opt-in. " + OPT_IN
    if observed:
        return (
            f"{mode} is on. Waiting for the extension to reconnect. "
            "If it is disabled, enable Hearth in chrome://extensions."
        )
    return (
        f"{mode} is on. The extension has not checked in. "
        f"In chrome://extensions, enable Hearth or load {extension_dir(directory)}."
    )


def _chosen_sites(origins: object) -> str:
    """Any-site mode with a Chrome that has not allowed every site: a choice, not a fault."""
    more = "Open Hearth from Chrome's extensions menu to allow a site or all sites."
    if not isinstance(origins, tuple) or not origins:
        return f"Connected. No site is allowed yet. {more}"
    count = "1 site" if len(origins) == 1 else f"{len(origins)} sites"
    names = ", ".join(origins)
    return f"Connected, reading the {count} allowed in Hearth's window: {names}. {more}"


def _any_site_details(
    settings: Settings, state: dict[str, object], stage: str
) -> dict[str, object]:
    layout = paths()
    mode = settings.connected_any_site
    connected = bool(state["connected"])
    if state.get("needs_resource_filter"):
        detail = FILTER_UPDATE
    elif state.get("any_site_active"):
        detail = (
            f"Connected, reading any site except those covered by {mode.rule_count()} "
            "protected-site rules."
        )
    elif connected:
        detail = _chosen_sites(state["origins"])
    elif stage != "staged":
        detail = "Run hearth browser access on to stage the Chrome extension."
    else:
        detail = _disconnected_detail(settings)
    try:
        used_total: int | str = sum(quota.counts(layout.home / "connected-reads.sqlite3").values())
    except (OSError, sqlite3.Error):
        used_total = "unknown"
    return state | {
        "installation": stage,
        "extension_loaded": True if connected else None,
        "any_site_detail": detail,
        "keepalive_detail": detail,  # Earlier status renderers can still explain the connection.
        "sites": [],
        "next_step": "",
        "per_origin_per_hour": mode.per_origin_per_hour,
        "total_per_hour": mode.total_per_hour,
        "used_this_hour": used_total,
        "update_notice": UNCONFIRMED if unconfirmed(stage_path(layout)) else "",
    }


def store_notice(layout: DaemonPaths) -> str:
    try:
        other = other_store_host(layout)
    except (OSError, ValueError) as exc:
        logger.warning("Cannot inspect the store extension's host: %s", type(exc).__name__)
        return ""
    if not other:
        return ""
    return (
        f"The Chrome Web Store copy of the extension talks to another hearth: {other}. "
        "Run hearth browser access on to use it with this one."
    )


def details(settings: Settings, state: dict[str, object]) -> dict[str, object]:
    result = _details(settings, state)
    if sys.platform != "win32":
        notice = store_notice(paths())
        clicked = clicks.line(
            paths().home / clicks.FILE, enabled=settings.connected_browser.click_checks
        )
        return (
            result
            | ({"store_notice": notice} if notice else {})
            | ({"clicks_line": clicked} if clicked else {})
        )
    # A config.toml copied from a Mac can enable it; its steps (install, load, connect) cannot work.
    if result.get("any_site_detail"):
        return result | {"any_site_detail": UNSUPPORTED, "keepalive_detail": UNSUPPORTED}
    return result | {"keepalive_detail": "", "next_step": UNSUPPORTED}


def _details(settings: Settings, state: dict[str, object]) -> dict[str, object]:
    layout = paths()
    stage = installation_state(layout)
    connected = bool(state["connected"])
    mode = settings.connected_any_site
    if mode.enabled:
        return _any_site_details(settings, state, stage)
    login = settings.connected_browser.login_fallback_origins
    check = settings.connected_check_fallback.origins
    grants = state["origins"]
    limits = settings.connected_limits
    origins = sorted(
        set(configured_origins(settings)).union(
            grants if isinstance(grants, tuple) and connected else ()
        )
    )
    try:
        used = quota.counts(layout.home / "connected-reads.sqlite3") if limits else {}
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Cannot inspect connected read quota: %s", type(exc).__name__)
        used = None
    sites = []
    for origin in origins:
        entry = settings.connected_limit(origin)
        rule = "any path"
        remaining: str | int = "unlimited" if origin in login else 0
        if entry is not None:
            if isinstance(entry, ProductPages):
                rule = f"{entry.layout_name} product pages"
            elif entry.path_prefixes:
                rule = "prefixes " + ", ".join(entry.path_prefixes)
            remaining = (
                "unknown"
                if used is None
                else max(0, entry.automatic_reads_per_hour - used.get(quota.origin_key(origin), 0))
            )
        modes = ["login"] if origin in login else []
        if origin in check:
            modes.append(
                "visitor check" if entry else f"visitor check disabled. {CHECK_LIMIT_STEP}"
            )
        sites.append(
            {
                "origin": origin,
                "path_rule": rule,
                "fallbacks": modes,
                "automatic_reads_left": remaining if origin in check or origin in login else 0,
            }
        )
    keepalive = keepalive_detail(settings, state, stage)
    next_step = ""
    if state.get("needs_resource_filter"):
        next_step = FILTER_UPDATE
    elif not connected:
        next_step = "" if keepalive else setup_step(stage)
    elif not grants or (isinstance(grants, tuple) and set(origins).difference(grants)):
        next_step = ALLOW
    elif stage != "staged":
        next_step = INSTALL
    return state | {
        "installation": stage,
        "keepalive_detail": keepalive,
        "update_notice": UNCONFIRMED if unconfirmed(stage_path(layout)) else "",
        "extension_loaded": True if connected else None,
        "sites": sites,
        "next_step": next_step,
    }


def render(state: object) -> str:
    if not isinstance(state, dict) or "installation" not in state:
        return str(state)  # An older daemon returns only connection, origins and busy.
    extra = (state.get("clicks_line"), state.get("store_notice"))
    return "\n".join((_render(state), *(text for text in extra if text)))


def _render(state: dict[str, Any]) -> str:
    connected = state["connected"]
    labels = {"missing": "not installed", "incomplete": "incomplete", "staged": "installed"}
    extension = "loaded in Chrome" if state["extension_loaded"] else "load status unconfirmed"
    lines = [
        f"Browser bridge: {labels[state['installation']]}. Extension: {extension}.",
        "Profile: connected"
        if state.get("kept")
        else (
            f"Profile: connected (idle deadline {state['idle_expires_at']})"
            if connected
            else "Profile: disconnected"
        ),
        "Read in progress: " + ("yes" if state["busy"] else "no"),
        "Granted origins: "
        + ((", ".join(state["origins"]) or "none") if connected else "unknown while disconnected"),
    ]
    if state.get("any_site_detail"):
        lines[-1:] = [
            state["any_site_detail"],
            f"Automatic reads per rolling hour: {state['per_origin_per_hour']} per origin "
            f"(lower configured caps apply), {state['total_per_hour']} total "
            f"({state['used_this_hour']} used).",
        ]
        if state.get("update_notice"):
            lines.append(state["update_notice"])
        return "\n".join(lines)
    if state.get("keepalive_detail"):
        lines.insert(2, state["keepalive_detail"])
    if not state["sites"]:
        lines.append("Automatic fallback sites: none")
    for site in state["sites"]:
        modes = ", ".join(site["fallbacks"]) or "none"
        lines.append(
            f"{site['origin']} | automatic fallback: {modes} | {site['path_rule']} | "
            f"automatic reads left this hour: {site['automatic_reads_left']}"
        )
    if state.get("update_notice"):
        lines.append(state["update_notice"])
    if state["next_step"]:
        lines.append(state["next_step"])
    return "\n".join(lines)
