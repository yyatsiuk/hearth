"""Load the frozen research questions and tie a capture to the exact gold used to score it."""

import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from hearth.text.urls import normalize_url


def fingerprint(case: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(case, sort_keys=True, default=str).encode()).hexdigest()


def tasks(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = yaml.safe_load(path.read_text())
    ids = set()
    for case in cases:
        name = case["id"]
        if not re.fullmatch(r"[a-z0-9-]+", name) or name in ids:
            raise ValueError(f"Duplicate or invalid task ID: {name}")
        ids.add(name)
        date.fromisoformat(str(case["checked"]))
        if not case["facts"] or not case["question"].strip():
            raise ValueError(f"Empty task: {name}")
        for fact in case["facts"]:
            if not fact["urls"] or re.search(fact["pattern"], "", re.I):
                raise ValueError(f"Empty source list or answer pattern: {name}")
            for url in fact["urls"]:
                normalize_url(url)
    return cases
