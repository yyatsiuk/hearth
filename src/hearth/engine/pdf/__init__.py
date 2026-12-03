"""Read PDF documents in an isolated worker."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.engine.pdf.reader import read_pdf

__all__ = ["read_pdf"]


def __getattr__(name: str) -> Any:
    if name == "read_pdf":
        from hearth.engine.pdf.reader import read_pdf  # noqa: PLC0415

        return read_pdf
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
