"""Dated copies of the inputs a benchmark 3 draw reads, with their sha256."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from evals.neutral.sample import write_private


class InputFreeze:
    def __init__(self, folder: Path, *, read_only: bool = False) -> None:
        self.folder = folder
        self.read_only = read_only

    def add(self, name: str, body: bytes) -> str:
        if not name or "/" in name or name.startswith("."):
            raise ValueError("unsafe freeze name")
        digest = hashlib.sha256(body).hexdigest()
        if self.read_only:
            return digest
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_private(self.folder / name, body)
        record = self.record()
        record[name] = digest
        write_private(self.folder / "sha256.json", json.dumps(record, sort_keys=True).encode())
        return digest

    def record(self) -> dict[str, str]:
        path = self.folder / "sha256.json"
        if not path.is_file():
            return {}
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            return {}
        return {str(key): str(value) for key, value in data.items()}
