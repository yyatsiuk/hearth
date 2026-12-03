"""Read an Office document as Markdown."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.engine.office.reader import office_markdown

__all__ = ["office_markdown"]


def __getattr__(name: str) -> Any:
    if name == "office_markdown":
        from hearth.engine.office.reader import office_markdown  # noqa: PLC0415

        return office_markdown
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
