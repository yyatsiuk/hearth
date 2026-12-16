"""Doctor's browser line on Linux: Chrome started the way a read starts it."""

from playwright.async_api import Error

from hearth.config import Settings
from hearth.egress.errors import network_kind
from hearth.engine.browser.chrome import XVFB_INSTALL, discover_chrome
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.detect.verdict import REFUSAL_STEPS
from hearth.setup.check import Check


async def linux_chrome_check(settings: Settings) -> Check:
    manager = ChromeManager(settings.browser)
    try:
        async with manager.page():
            windowed = manager.windowed
        chosen = discover_chrome(settings.browser.chrome_app, None)
    except (Error, RuntimeError, ValueError, OSError) as exc:
        reason = next(iter(str(exc).splitlines()), type(exc).__name__)
        remedy = REFUSAL_STEPS.get(network_kind(reason), "")
        return Check(name="Chrome", passed=False, detail=f"{reason}. {remedy}".rstrip())
    finally:
        await manager.close()
    name = str(chosen) if chosen else "Playwright's Chromium"
    detail = f"{name} runs {'in a window nobody sees' if windowed else 'headless'}"
    notes = _notes(settings, windowed, manager.screen_problem)
    return Check(
        name="Chrome", passed=True, warning=bool(notes), detail=". ".join((detail, *notes))
    )


def _notes(settings: Settings, windowed: bool, screen_problem: str | None) -> tuple[str, ...]:
    """What keeps this browser from being as good or as safe as it could be."""
    notes = []
    if screen_problem:
        notes.append(f"It has no window, which more sites accept: {screen_problem}")
    elif not windowed and settings.browser.mode != "headless":
        notes.append(
            "More sites accept a Chrome that has a window. For one that nobody sees, run "
            + XVFB_INSTALL
        )
    if not settings.browser.sandbox:
        notes.append("Its sandbox is off (browser.sandbox)")
    return tuple(notes)
