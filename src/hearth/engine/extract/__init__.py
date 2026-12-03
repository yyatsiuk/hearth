"""Distill a snapshot and emit Markdown."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.engine.extract.distiller import distill
    from hearth.engine.extract.markdown import to_markdown

__all__ = ["distill", "to_markdown"]


def __getattr__(name: str) -> Any:
    if name == "distill":
        from hearth.engine.extract.distiller import distill  # noqa: PLC0415

        return distill
    if name == "to_markdown":
        from hearth.engine.extract.markdown import to_markdown  # noqa: PLC0415

        return to_markdown
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
