"""Rotated JSON diagnostics without URL paths, query strings or page content."""

import json
import logging
import os
import re
import stat
from datetime import UTC, datetime
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path

from hearth.config import DaemonSettings


def private_log_opener(path: str, flags: int, *, dir_fd: int | None = None) -> int:
    descriptor = os.open(path, flags | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("Expected a regular log file")
        os.fchmod(descriptor, 0o600)
    except OSError:
        os.close(descriptor)
        raise
    return descriptor


class PrivateRotatingFileHandler(RotatingFileHandler):
    def _open(self) -> TextIOWrapper:
        return open(
            self.baseFilename,
            "a",
            encoding=self.encoding,
            errors=self.errors,
            opener=private_log_opener,
        )


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = (
            dict(record.msg)
            if isinstance(record.msg, dict)
            else {
                "operation": "diagnostic",
                "logger": record.name,
                "status": record.levelname.lower(),
            }
        )
        if record.exc_info:
            # Keep stack frames and exception text, but never log URL query/fragment data.
            fields["traceback"] = re.sub(
                r"(https?://[^\s/?#]+)[^\s]*",
                r"\1/[redacted]",
                self.formatException(record.exc_info),
            )
        return json.dumps({"time": datetime.now(UTC).isoformat(), **fields}, ensure_ascii=False)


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
