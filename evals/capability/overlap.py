"""Keep exact page matches private. The standalone report consists of one integer."""

import argparse
import hashlib
import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag

import yaml

URL = re.compile(r"""https?://[^\s<>"'`]+""", re.IGNORECASE)
CASES = Path(__file__).resolve().parents[1] / "cases"


def key(url: str) -> bytes:
    return hashlib.sha256(urldefrag(url).url.encode()).digest()


def _contents(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _contents(k)
            yield from _contents(v)
    elif isinstance(value, list):
        for item in value:
            yield from _contents(item)
    elif isinstance(value, str):
        raw = value.strip()
        if URL.fullmatch(raw):
            # A URL field can legitimately end in punctuation or contain balanced parentheses.
            yield raw
            return
        for m in URL.finditer(raw):
            token = m.group()
            yield token
            token = token.rstrip(".,;:!?")
            for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
                while token.endswith(closing) and token.count(closing) > token.count(opening):
                    token = token[:-1]
            yield token


def _urls(path: Path) -> Iterator[str]:
    if path.is_symlink():
        raise ValueError("refusing linked panel input")
    with path.open(encoding="utf-8") as stream:
        try:
            if path.suffix == ".jsonl":
                for line in stream:
                    if line.strip():
                        yield from _contents(json.loads(line))
            elif path.suffix == ".json":
                yield from _contents(json.load(stream))
            else:
                for doc in yaml.safe_load_all(stream):
                    yield from _contents(doc)
        except (ValueError, yaml.YAMLError):
            # Parser exceptions can include the private line in their diagnostics.
            raise ValueError("invalid development panel source manifest") from None


def exclusions(files: Iterable[Path]) -> frozenset[bytes]:
    return frozenset(key(url) for path in files for url in _urls(path))


def load(private_evals: Path, cases: Path = CASES) -> frozenset[bytes]:
    """Only read authored inputs, never trace files, cached responses or provider logs."""
    private_evals = private_evals.expanduser().resolve()
    if any(
        private_evals.is_relative_to(Path.home() / ".hearth" / name)
        for name in ("ranking", "logs", "passes.json")
    ):
        raise ValueError("choose the development eval folder")
    panels = private_evals / "panels"
    if panels.is_symlink() or not panels.is_dir() or not cases.is_dir():
        raise ValueError("missing development panels or public eval cases")
    paths = list(cases.glob("*.yaml"))
    panels_root = panels.resolve()
    manifests = [
        path
        for name in (
            "questions.jsonl",
            "sources.json",
            "cases.jsonl",
            "cases.yaml",
            "cases.yml",
            "tasks.jsonl",
            "targets.jsonl",
            "targets.json",
        )
        for path in panels.rglob(name)
    ]
    if not manifests or any(not path.resolve().is_relative_to(panels_root) for path in manifests):
        raise ValueError("missing or unconfined development inputs")
    return exclusions([*paths, *manifests])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tasks", type=Path)
    p.add_argument("--private-evals", type=Path, default=Path.home() / ".hearth/evals")
    args = p.parse_args()
    blocked = load(args.private_evals)
    with args.tasks.open() as stream:
        print(sum(key(json.loads(line)["url"]) in blocked for line in stream))


if __name__ == "__main__":
    main()
