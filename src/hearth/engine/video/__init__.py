"""Read video metadata and transcripts."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.engine.video.reader import read

__all__ = ["read"]


def __getattr__(name: str) -> Any:
    if name == "read":
        from hearth.engine.video.reader import read  # noqa: PLC0415

        return read
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
