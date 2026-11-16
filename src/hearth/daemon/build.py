"""Cheap code identity for restarting a daemon after a local package edit."""

import hashlib
from pathlib import Path


def package_directory() -> Path:
    return Path(__file__).resolve().parents[1]


def build_id() -> str:
    package = package_directory()
    digest = hashlib.sha256()
    for source in sorted(package.rglob("*.py")):
        stat = source.stat()
        digest.update(f"{source.relative_to(package)}:{stat.st_mtime_ns}:{stat.st_size}\n".encode())
    return digest.hexdigest()[:16]
