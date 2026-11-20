"""Operator diagnostics. No profile inspection, no visits and no quota reservations."""

import logging
import sqlite3

from hearth.config import Settings
from hearth.connected_browser import quota
from hearth.connected_browser.install import installation_state, stage_path
from hearth.connected_browser.limits import CHECK_LIMIT_STEP, ConnectedProductPages
from hearth.connected_browser.updates import UNCONFIRMED, unconfirmed
from hearth.daemon.paths import paths

logger = logging.getLogger(__name__)
INSTALL = "Run hearth browser install."
LOAD = "In chrome://extensions, enable Developer mode and Load unpacked from the printed directory."
CONNECT = "Click Connect in the Hearth extension."
ALLOW = (
    "In the Hearth extension, click Allow beside the site or enter its origin and click Add site."
)


def setup_step(stage: str, *, connected: bool = False) -> str:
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
                *(rule.origin for rule in settings.connected_read_limits),
                *(rule.origin for rule in settings.connected_product_pages),
            }
        )
    )


def details(settings: Settings, state: dict[str, object]) -> dict[str, object]:
    layout = paths()
    stage = installation_state(layout)
    connected = bool(state["connected"])
    login = settings.connected_browser.login_fallback_origins
    check = settings.connected_check_fallback.origins
    grants = state["origins"]
    limits = (*settings.connected_product_pages, *settings.connected_read_limits)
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
            if isinstance(entry, ConnectedProductPages):
                rule = f"{entry.layout} product pages"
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
    next_step = ""
    if not connected:
        next_step = setup_step(stage)
    elif not grants or (isinstance(grants, tuple) and set(origins).difference(grants)):
        next_step = ALLOW
    elif stage != "staged":
        next_step = INSTALL
    return state | {
        "installation": stage,
        "update_notice": UNCONFIRMED if unconfirmed(stage_path(layout)) else "",
        "extension_loaded": True if connected else None,
        "sites": sites,
        "next_step": next_step,
    }


def render(state: object) -> str:
    if not isinstance(state, dict) or "installation" not in state:
        return str(state)  # An older daemon returns only connection, origins and busy.
    connected = state["connected"]
    labels = {"missing": "not installed", "incomplete": "incomplete", "staged": "installed"}
    extension = "loaded in Chrome" if state["extension_loaded"] else "load status unconfirmed"
    lines = [
        f"Browser bridge: {labels[state['installation']]}. Extension: {extension}.",
        f"Profile: connected (idle deadline {state['idle_expires_at']})"
        if connected
        else "Profile: disconnected",
        "Read in progress: " + ("yes" if state["busy"] else "no"),
        "Granted origins: "
        + ((", ".join(state["origins"]) or "none") if connected else "unknown while disconnected"),
    ]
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
