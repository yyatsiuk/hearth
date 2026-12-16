"""Rotated JSON diagnostics without URL paths, query strings or page content.

An address with a space inside a longer string built before logging has no reliable end.
Call sites cover this case by passing only a host or origin.
"""

import json
import logging
import sys
import time
import traceback
from collections.abc import Mapping
from datetime import UTC, datetime
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path, PurePath
from types import TracebackType

from hearth.config import DaemonSettings
from hearth.config.private_files import private_file_opener
from hearth.daemon.log_privacy import abbreviate_home, address_argument, redact_urls

_MESSAGE_LIMIT = 128
_TRACE_LIMIT = 16
_CUT = "…"
# JSON already escapes C0. Keep C1, line separators and bidi controls off the physical log line.
_DISPLAY_ESCAPES = {
    code: f"\\u{code:04x}"
    for code in (*range(0x80, 0xA0), *range(0x2028, 0x202F), *range(0x2066, 0x206A))
}


# How long a Windows daemon keeps writing to a full log that a reader holds before it tries again.
_ROTATION_RETRY_S = 60.0


class PrivateRotatingFileHandler(RotatingFileHandler):
    # An instance can set this to run the Windows form on another system.
    windows = sys.platform == "win32"
    _retry_at = 0.0

    def shouldRollover(self, record: logging.LogRecord) -> int:
        if self.windows and time.monotonic() < self._retry_at:
            return 0
        return super().shouldRollover(record)

    def doRollover(self) -> None:
        """Rotate; on Windows a log that a reader holds open stays in use until a later try.

        Windows cannot rename a file that `hearth daemon logs` or another process has open.
        Probing the rename first keeps the older backups where they are, and the record that
        triggered the rotation still goes to the current file.
        """
        if not self.windows:
            super().doRollover()
            return
        try:
            if self.stream:
                self.stream.close()
                self.stream = None
            probe = self.baseFilename + ".probe"
            Path(self.baseFilename).replace(probe)
            Path(probe).replace(self.baseFilename)
            super().doRollover()
        except PermissionError:
            self._retry_at = time.monotonic() + _ROTATION_RETRY_S
            if self.stream is None:
                self.stream = self._open()

    def _open(self) -> TextIOWrapper:
        return open(
            self.baseFilename,
            "a",
            encoding=self.encoding,
            newline="\n",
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


def _message(record: logging.LogRecord, home: str) -> str:
    template = str(record.msg)
    if not record.args:
        return template
    try:
        if isinstance(record.args, Mapping):
            return template % _clean_fields(record.args, home)
        return template % tuple(_clean_value(value, home) for value in record.args)
    except Exception:  # A broken format or argument must not lose the diagnostic.
        return template


def _bounded_text(value: str, home: str) -> str:
    text = abbreviate_home(redact_urls(value), home)
    return text if len(text) <= _MESSAGE_LIMIT else text[: _MESSAGE_LIMIT - 1] + _CUT


def _clean_text(value: object, home: str) -> str:
    if isinstance(value, BaseException):
        return type(value).__name__
    if isinstance(value, PurePath):
        return "[path]"
    return _bounded_text(address_argument(str(value)), home)


def _clean_fields[K](fields: Mapping[K, object], home: str) -> dict[str, object]:
    result = {}
    for key, value in fields.items():
        cleaned = _clean_value(key, home)
        # JSON spells primitive keys like their values (e.g. true and null).
        name = cleaned if isinstance(cleaned, str) else _bounded_text(json.dumps(cleaned), home)
        result[name] = _clean_value(value, home)
    return result


def _clean_value(value: object, home: str) -> object:
    # Keep numbers for %d and %f, and preserve JSON scalar types in structured rows.
    if value is None or type(value) in (bool, int, float):
        return value
    if isinstance(value, Mapping):
        return _clean_fields(value, home)
    if isinstance(value, list):
        return [_clean_value(item, home) for item in value]
    if isinstance(value, tuple):
        return tuple(_clean_value(item, home) for item in value)
    return _clean_text(value, home)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        home = str(Path.home())
        fields = (
            _clean_fields(record.msg, home)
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
            fields["message"] = _bounded_text(_message(record, home), home)
        if record.exc_info:
            fields["traceback"] = _traceback(record.exc_info[1], record.exc_info[2])
        row = json.dumps({"time": datetime.now(UTC).isoformat(), **fields}, ensure_ascii=False)
        return abbreviate_home(row, json.dumps(home, ensure_ascii=False)[1:-1]).translate(
            _DISPLAY_ESCAPES
        )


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
