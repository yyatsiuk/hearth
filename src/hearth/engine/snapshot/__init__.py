"""The rendered page captured from Chrome."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import PageSnapshot

__all__ = ["PageSnapshot"]


def __getattr__(name: str) -> Any:
    if name == "PageSnapshot":
        from hearth.engine.snapshot.page import PageSnapshot  # noqa: PLC0415

        return PageSnapshot
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
