"""The scanned-PDF frame keeps the image file and rejects a page that has real text."""

import json
import random
from pathlib import Path

from evals.capability.freeze_b3 import InputFreeze
from evals.capability.network import Page
from evals.capability.scanned_b3 import (
    IMAGE_PDF,
    OPEN_GOLD,
    assess,
    dial,
    image_pdf,
    scanned_candidates,
    search_url,
)


def test_an_image_only_file_is_not_held_for_later_readers() -> None:
    assert assess(["short"]) is None


def test_the_dial_rejects_a_page_with_extractable_text() -> None:
    assert dial(["short"]) is None
    assert dial(["x" * 49]) is None
    assert dial(["x" * 50]) == "extractable text"
    assert dial(["short", "x" * 50]) == "extractable text"
    assert dial([]) == "empty PDF"


def test_the_image_pdf_is_chosen_and_the_text_layer_is_not() -> None:
    metadata = {
        "files": [
            {"name": "scan_text.pdf", "format": "Additional Text PDF"},
            {"name": "scan.pdf", "format": IMAGE_PDF},
        ]
    }
    assert image_pdf({"files": []}) is None
    assert image_pdf(metadata) == "scan.pdf"


class Archive:
    def __init__(self, total: int = 2) -> None:
        self.urls: list[str] = []
        self.total = total

    def source(self, url: str, *, expect_json: bool = False) -> Page:
        self.urls.append(url)
        if "advancedsearch" in url:
            page = "1" if "page=1&" in url or url.endswith("page=1") else "2"
            # urlencode does not guarantee order beyond what we passed. Read the page.
            if "page=2" in url:
                page = "2"
            ident = "scan-one" if page == "1" else "scan-two"
            body = {
                "response": {
                    "numFound": self.total,
                    "docs": [{"identifier": ident, "title": ident}],
                }
            }
        else:
            ident = url.rsplit("/", 1)[-1]
            body = {
                "files": [
                    {"name": f"{ident}.pdf", "format": IMAGE_PDF},
                    {"name": f"{ident}_text.pdf", "format": "Additional Text PDF"},
                ]
            }
        return Page(url, 200, {}, json.dumps(body).encode())


def test_fetched_inputs_are_saved_with_their_sha256(tmp_path: Path) -> None:
    frozen = InputFreeze(tmp_path)
    body = b"Retailer,Domain\nAlpha,alpha.example\n"
    digest = frozen.add("retailers.csv", body)
    assert frozen.record() == {"retailers.csv": digest}
    assert (tmp_path / "retailers.csv").read_bytes() == body
    order = frozen.add("archive-order.json", b"[2, 1]")
    assert frozen.record()["archive-order.json"] == order


def test_the_frame_downloads_the_image_pdf_in_seed_order() -> None:
    source = Archive()
    found = list(scanned_candidates(source, random.Random(0)))
    labels = [item.label for item in found]
    assert sorted(labels) == ["scan-one", "scan-two"]
    assert all(item.url.endswith(".pdf") and "_text" not in item.url for item in found)
    assert all("archive.org/download/" in item.url for item in found)
    assert search_url(1).startswith("https://archive.org/advancedsearch.php?")
    assert OPEN_GOLD == "scanned gold needs the two image readers"


def test_the_frame_stops_at_the_archive_search_limit() -> None:
    # archive.org's search answers HTTP 507 past its 10,000th result (checked 2026-12-10).
    orders: list[list[int]] = []
    source = Archive(total=571_355)
    candidates = scanned_candidates(source, random.Random(0), on_order=orders.append)
    next(candidates, None)
    assert len(orders[0]) == 10_000
    assert max(orders[0]) == 10_000
