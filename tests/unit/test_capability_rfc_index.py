"""RFC frames hold only RFCs whose index entry lists the format the draw reads.

Only 1,546 of the 9,878 RFC index entries list a PDF (2026-12-07). Building /rfc/<id>.pdf for
every entry made 13 of 14 drawn PDF candidates answer 404; the index's format list predicted
the reply for all ten RFCs checked by hand.
"""

from datetime import date
from pathlib import Path

from evals.capability.network import Network, Page, Rules
from evals.capability.pools_index import Index

INDEX = "https://www.rfc-editor.org/rfc-index.xml"
ENTRIES = {
    "RFC8": ["PDF"],
    "RFC525": ["HTML", "PDF", "PS", "TXT"],
    "RFC1093": ["HTML", "TXT"],
    "RFC9315": ["HTML", "PDF", "TXT", "XML"],
}


class FakeRfc(Network):
    def __init__(self, root: Path) -> None:
        super().__init__(root, Rules((), frozenset()))

    def get(
        self,
        url: str,
        *,
        cache: bool = True,
        limit: int = 150_000_000,
        browser_ua: bool = False,
        expect_json: bool = False,
    ) -> Page:
        assert url == INDEX
        entries = "".join(
            f"<rfc-entry><doc-id>{doc}</doc-id><format>"
            + "".join(f"<file-format>{f}</file-format>" for f in formats)
            + "</format></rfc-entry>"
            for doc, formats in ENTRIES.items()
        )
        body = f'<rfc-index xmlns="https://www.rfc-editor.org/rfc-index">{entries}</rfc-index>'
        return Page(url, 200, {}, body.encode())


def test_each_frame_lists_only_rfcs_published_in_its_format(tmp_path: Path) -> None:
    index = Index(FakeRfc(tmp_path), date(2026, 12, 7))
    assert [c.url for c in index.rfcs(pdf=True)] == [
        "https://www.rfc-editor.org/rfc/rfc8.pdf",
        "https://www.rfc-editor.org/rfc/rfc525.pdf",
        "https://www.rfc-editor.org/rfc/rfc9315.pdf",
    ]
    assert [c.url for c in index.rfcs(pdf=False)] == [
        "https://www.rfc-editor.org/rfc/rfc525.html",
        "https://www.rfc-editor.org/rfc/rfc1093.html",
        "https://www.rfc-editor.org/rfc/rfc9315.html",
    ]
