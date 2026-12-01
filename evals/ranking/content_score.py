"""nDCG@10 with one gain per distinct stored page text."""

import hashlib
import json
import re

from evals.ranking.pool import page_path
from evals.ranking.score import Grades, ndcg

_MERMAID_ID = re.compile(r"mermaid-\d+")
_LINK_TARGET = re.compile(r"\]\((?:[^()]|\([^()]*\))*\)")


def stored_text_key(url: str) -> bytes | None:
    """Use the pair audit's token sequence, preserving case, headings and link labels."""
    try:
        raw = page_path(url).read_bytes()
    except FileNotFoundError:
        return None
    text = json.loads(raw).get("markdown") or ""
    text = _LINK_TARGET.sub("]", _MERMAID_ID.sub("mermaid-ID", text))
    normalized = " ".join(text.split())
    return hashlib.sha256(normalized.encode()).digest() if normalized else None


def content_ndcg(urls: list[str], grades: Grades, texts: dict[str, bytes | None]) -> float:
    """A second copy keeps its position. The ideal can place the highest-graded copy first."""
    ideal: dict[bytes | str, int] = {}
    for url, grade in grades.items():
        key = texts[url] or url  # Missing texts each have their own URL as identity.
        ideal[key] = max(ideal.get(key, 0), grade or 0)

    ranked = []
    seen: set[bytes] = set()
    for url in urls:
        if url not in grades:
            continue
        text = texts[url]
        ranked.append(0 if text in seen else (grades[url] or 0))
        if text is not None:
            seen.add(text)
        if len(ranked) == 10:
            break
    return ndcg(ranked, list(ideal.values()), 10)
