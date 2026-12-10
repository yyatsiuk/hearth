"""Image-only PDFs. The dial is extractable text; the image readers are open."""

import random
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote, urlencode

from evals.capability.network import Page, PoolError

# format:"Image-Only PDF Metadata JSON" matched 571078 public items on 2026-12-10.
# The scan is the file whose format is Image Container PDF. Additional Text PDF is
# the Archive's own OCR layer and is not the task file.
ARCHIVE_SEARCH = "https://archive.org/advancedsearch.php"
ARCHIVE_QUERY = 'format:"Image-Only PDF Metadata JSON"'
IMAGE_PDF = "Image Container PDF"
SCAN_MAX_CHARS = 50
# tesseract 5.5.3 is installed on the draw machine. It is Apache-2.0 and it is not
# Apple Vision, which is what hearth uses. Gold stands when tesseract and two
# no-tool readers shown the page image agree, two of three. The author call takes
# text, not a page image, so those readers are not wired.
OCR_ENGINE = "tesseract"
OPEN_GOLD = "scanned gold needs the two image readers"


class _Source(Protocol):
    def source(self, url: str, *, expect_json: bool = False) -> Page: ...


@dataclass(frozen=True)
class ScannedHit:
    url: str
    kind: str = "pdf"
    label: str = ""


def search_url(page: int) -> str:
    query = urlencode(
        (
            ("q", ARCHIVE_QUERY),
            ("fl[]", "identifier"),
            ("fl[]", "title"),
            ("fl[]", "creator"),
            ("fl[]", "year"),
            ("sort[]", "identifier asc"),
            ("rows", "1"),
            ("page", str(page)),
            ("output", "json"),
        )
    )
    return f"{ARCHIVE_SEARCH}?{query}"


def image_pdf(metadata: dict[str, object]) -> str | None:
    """The image-only PDF's file name, never the Archive's text-layer PDF."""
    files = metadata.get("files")
    if not isinstance(files, list):
        return None
    names = sorted(
        str(item["name"])
        for item in files
        if isinstance(item, dict) and item.get("format") == IMAGE_PDF and item.get("name")
    )
    return names[0] if names else None


def download_url(identifier: str, name: str) -> str:
    return f"https://archive.org/download/{quote(identifier)}/{quote(name)}"


def dial(pages: list[str]) -> str | None:
    """None when every page has under 50 extractable characters."""
    if not pages:
        return "empty PDF"
    if any(len(page.strip()) >= SCAN_MAX_CHARS for page in pages):
        return "extractable text"
    return None


def assess(pages: list[str]) -> str:
    """Why this PDF cannot yet be a task. The dial fails closed on real text."""
    failed = dial(pages)
    if failed:
        return failed
    if shutil.which(OCR_ENGINE) is None:
        return "tesseract is not installed"
    return OPEN_GOLD


def scanned_candidates(source: _Source, rng: random.Random) -> Iterator[ScannedHit]:
    """Seeded pages of the Archive search. One metadata read names the image PDF."""
    first = _search(source, 1)
    total = _total(first)
    order = list(range(1, total + 1))
    rng.shuffle(order)
    for number in order:
        payload = first if number == 1 else _search(source, number)
        doc = _doc(payload)
        if doc is None:
            raise PoolError("archive search changed during the draw; retry with the same seed")
        meta = source.source(
            f"https://archive.org/metadata/{quote(doc['identifier'])}", expect_json=True
        ).json()
        name = image_pdf(meta if isinstance(meta, dict) else {})
        if name is None:
            ident = quote(str(doc["identifier"]))
            yield ScannedHit(f"https://archive.org/metadata/{ident}", "missing-resource")
            continue
        label = str(doc.get("title") or "")
        yield ScannedHit(download_url(doc["identifier"], name), "pdf", label)


def _search(source: _Source, page: int) -> dict[str, object]:
    body = source.source(search_url(page), expect_json=True).json()
    if not isinstance(body, dict):
        raise PoolError("archive search did not return JSON; retry with the same seed")
    return body


def _total(payload: dict[str, object]) -> int:
    response = payload.get("response")
    if not isinstance(response, dict) or not isinstance(response.get("numFound"), int):
        raise PoolError("archive search has no result count; retry with the same seed")
    total = response["numFound"]
    if total < 1:
        raise PoolError("archive search returned no image-only PDFs")
    return total


def _doc(payload: dict[str, object]) -> dict[str, object] | None:
    response = payload.get("response")
    docs = response.get("docs") if isinstance(response, dict) else None
    if not isinstance(docs, list) or not docs:
        return None
    doc = docs[0]
    if not isinstance(doc, dict) or not isinstance(doc.get("identifier"), str):
        return None
    return doc
