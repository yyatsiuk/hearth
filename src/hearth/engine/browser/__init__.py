"""Chrome capture and its browser manager."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.engine.browser.driver import ChromeManager

__all__ = ["ChromeManager"]


def __getattr__(name: str) -> Any:
    if name == "ChromeManager":
        from hearth.engine.browser.driver import ChromeManager  # noqa: PLC0415

        return ChromeManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
