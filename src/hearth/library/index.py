"""Full-text search over mirrored sections, kept current by comparing file stamps.

A crawl can finish long after the request that started it, so nothing has to tell the index
about new pages: every search first re-reads only files whose size or mtime changed.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from hearth.search.words import STOP
from hearth.sections import sections

_FRONT = re.compile(r"\A---\n(.*?)\n---\n\n?", re.S)
_WORD = re.compile(r"[\w.-]+", re.U)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, stamp TEXT NOT NULL, url TEXT);
CREATE TABLE IF NOT EXISTS used (mirror TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(
    heading, body, path UNINDEXED, url UNINDEXED, first UNINDEXED, last UNINDEXED,
    mirror UNINDEXED, tokenize = 'porter unicode61'
);
"""


@dataclass(frozen=True, slots=True)
class Hit:
    heading: str
    path: Path
    url: str
    first: int  # 1-based line numbers in the file
    last: int
    snippet: str


@dataclass(frozen=True, slots=True)
class Chunk:
    heading: str
    body: str
    first: int
    last: int


def chunks(text: str) -> tuple[str, str, list[Chunk]]:
    """Front matter URL and title, and each heading's own text with its file line range."""
    match = _FRONT.match(text)
    meta: dict[str, object] = {}
    if match:
        for line in match.group(1).splitlines():
            key, _, value = line.partition(": ")
            try:
                meta[key] = json.loads(value)
            except ValueError:
                continue
    body = text[match.end() :] if match else text
    offset_lines = text[: match.end()].count("\n") if match else 0
    url, title = str(meta.get("url") or ""), str(meta.get("title") or "")
    found = sections(body)
    starts = [section.start for section in found]
    pieces = []
    if not found or starts[0] > 0:
        lead = starts[0] if found else len(body)
        last = offset_lines + max(1, body.count("\n", 0, lead))
        pieces.append(Chunk(title, body[:lead], offset_lines + 1, last))
    for index, section in enumerate(found):
        end = starts[index + 1] if index + 1 < len(found) else len(body)
        first = offset_lines + body.count("\n", 0, section.start) + 1
        pieces.append(
            Chunk(
                " > ".join(section.path),
                body[section.start : end],
                first,
                first + body.count("\n", section.start, end) - 1,
            )
        )
    return url, title, [piece for piece in pieces if piece.body.strip()]


class LibraryIndex:
    def __init__(self, library: Path) -> None:
        self.library = library
        self.database = library / "index.db"

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.library.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database, timeout=10)) as connection:
            connection.executescript(_SCHEMA)
            with connection:
                yield connection

    def refresh(self, directories: Iterable[Path]) -> int:
        """Index the live mirrors' new and changed pages and drop the rest; returns re-reads."""
        pages = {
            str(path): path
            for directory in directories
            for path in directory.glob("*.md")
            if path.name != "index.md"
        }
        changed = 0
        with self._connect() as db:
            known = dict(db.execute("SELECT path, stamp FROM files").fetchall())
            for name in set(known) - set(pages):
                db.execute("DELETE FROM chunks WHERE path = ?", (name,))
                db.execute("DELETE FROM files WHERE path = ?", (name,))
            for name, path in pages.items():
                info = path.stat()
                stamp = f"{info.st_size}:{info.st_mtime_ns}"
                if known.get(name) == stamp:
                    continue
                url, _, pieces = chunks(path.read_text(errors="replace"))
                mirror = str(path.parent)
                db.execute("DELETE FROM chunks WHERE path = ?", (name,))
                db.executemany(
                    "INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(p.heading, p.body, name, url, p.first, p.last, mirror) for p in pieces],
                )
                db.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?)", (name, stamp, url))
                changed += 1
        return changed

    def search(
        self, query: str, directories: Iterable[Path], site: str | None = None, limit: int = 10
    ) -> list[Hit]:
        words = _WORD.findall(query)
        if not words:
            return []
        # A qualifier alone (e.g. "default" in "work_mem default") cannot establish
        # a subject match. It remains searchable when it is the subject of the question.
        subjects = [w for w in words if w.casefold() not in STOP and w.casefold() != "default"]
        content = subjects or [w for w in words if w.casefold() not in STOP]
        if not content:
            return []
        pattern_words = "|".join(re.escape(w.strip(".")) for w in content if w.strip("."))
        if not pattern_words:
            return []
        subject = re.compile(rf"(?<!\w)(?:{pattern_words})(?!\w)", re.I)

        def holds_word(heading: str, body: str) -> bool:
            return bool(subject.search(heading) or subject.search(body))

        self.refresh(directories)
        hits: list[Hit] = []
        # Every word first; then any word, so a long natural-language query still finds pages.
        for joiner in (" AND ", " OR "):
            expression = joiner.join(f'"{word}"' for word in words)
            sql = (
                "SELECT heading, path, url, first, last, "
                "snippet(chunks, 1, '[', ']', ' … ', 16), mirror FROM chunks "
                "WHERE chunks MATCH ? AND (? IS NULL OR path LIKE ?) AND holds_word(heading, body) "
                "ORDER BY bm25(chunks, 4.0, 1.0) LIMIT ?"
            )
            pattern = f"%/docs/{site}/%" if site else None
            with self._connect() as db:
                db.create_function("holds_word", 2, holds_word)
                rows = db.execute(sql, (expression, pattern, pattern, limit)).fetchall()
                now = time.time()
                db.executemany(
                    "INSERT OR REPLACE INTO used VALUES (?, ?)", [(row[6], now) for row in rows]
                )
            # Retain the ranked candidates and their order; only list a section whose
            # heading or full text supports at least one content word of the question.
            hits = [
                Hit(
                    row[0], Path(row[1]), row[2], int(row[3]), int(row[4]), " ".join(row[5].split())
                )
                for row in rows
            ]
            if rows or len(words) == 1:
                break
        return hits

    def last_used(self) -> dict[Path, float]:
        if not self.database.exists():
            return {}
        with self._connect() as db:
            return {Path(mirror): at for mirror, at in db.execute("SELECT mirror, at FROM used")}

    def mark_used(self, mirror: Path) -> None:
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO used VALUES (?, ?)", (str(mirror), time.time()))
