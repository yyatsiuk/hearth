"""Rotated JSON diagnostics without URL paths, query strings or page content."""

import json
import logging
import traceback
from datetime import UTC, datetime
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType

from hearth.config import DaemonSettings
from hearth.config.private_files import private_file_opener
from hearth.daemon.log_privacy import abbreviate_home, redact_urls

_MESSAGE_LIMIT = 128
_TRACE_LIMIT = 16
_CUT = "…"


class PrivateRotatingFileHandler(RotatingFileHandler):
    def _open(self) -> TextIOWrapper:
        return open(
            self.baseFilename,
            "a",
            encoding=self.encoding,
            errors=self.errors,
            opener=private_file_opener,
        )


def _traceback(error: BaseException | None, tb: TracebackType | None) -> str:
    """Frame locations and classes, including causes, without source, locals or messages."""
    lines: list[str] = []
    seen: set[int] = set()
    pending = [(error, tb)]
    frames = 0
    while pending:
        error, tb = pending.pop()
        if error is None or id(error) in seen:
            continue
        if len(seen) == _TRACE_LIMIT:
            lines.append(_CUT)
            break
        seen.add(id(error))
        lines.append(type(error).__name__)
        for frame, number in traceback.walk_tb(tb):
            if frames == _TRACE_LIMIT:
                return "\n".join([*lines, _CUT])
            frames += 1
            module = frame.f_globals.get("__name__", "")
            lines.append(f"  {module}.{frame.f_code.co_name}:{number}")
        if isinstance(error, BaseExceptionGroup):
            pending.extend(
                (child, child.__traceback__)
                for child in reversed(error.exceptions[: _TRACE_LIMIT + 1])
            )
        cause = error.__cause__
        if cause is None and not error.__suppress_context__:
            cause = error.__context__
        if cause is not None:
            pending.append((cause, cause.__traceback__))
    return "\n".join(lines)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        home = str(Path.home())
        fields = (
            dict(record.msg)
            if isinstance(record.msg, dict)
            else {
                "operation": "diagnostic",
                "logger": record.name,
                "status": record.levelname.lower(),
            }
        )
        # The root handler also receives arbitrary dependency output (e.g. Uvicorn
        # logs the ASGI lifespan failure as an already-formatted string).
        if (
            isinstance(record.msg, str)
            and record.name.startswith("hearth.")
            and record.name.partition(".")[2].partition(".")[0] not in {"mcp", "cli"}
        ):
            try:
                fields["message"] = record.getMessage()
            except Exception:  # A broken format or argument must not lose the diagnostic.
                fields["message"] = record.msg
        if isinstance(message := fields.get("message"), str):
            message = abbreviate_home(redact_urls(message), home)
            fields["message"] = (
                message if len(message) <= _MESSAGE_LIMIT else message[: _MESSAGE_LIMIT - 1] + _CUT
            )
        if record.exc_info:
            fields["traceback"] = _traceback(record.exc_info[1], record.exc_info[2])
        row = json.dumps({"time": datetime.now(UTC).isoformat(), **fields}, ensure_ascii=False)
        return abbreviate_home(row, json.dumps(home, ensure_ascii=False)[1:-1])


def configure_logging(path: Path, settings: DaemonSettings) -> logging.Logger:
    path.parent.mkdir(parents=True, exist_ok=True)
    for backup in path.parent.glob(f"{path.name}.*"):
        if backup.suffix[1:].isdigit() and not backup.is_symlink():
            backup.chmod(0o600)
    handler = PrivateRotatingFileHandler(
        path, maxBytes=settings.log_max_bytes, backupCount=settings.log_backups, encoding="utf-8"
    )
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    for existing in root.handlers:
        existing.close()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    return logging.getLogger("hearth.requests")


def log_request(
    logger: logging.Logger, operation: str, milliseconds: int, fields: dict[str, object]
) -> None:
    logger.info(
        {
            "time": datetime.now(UTC).isoformat(),
            "operation": operation,
            "host": "",
            "tier": None,
            "status": "ok",
            "block_kind": None,
            "milliseconds": milliseconds,
            "words": 0,
            "cached": False,
            **fields,
        }
    )
