"""Supreme Court slip opinions carry no title or author in their PDF metadata.

The trial on 2026-12-10 found 0 of 40 opinions nameable from metadata, so T1's Supreme Court
slots could never fill. The Court's own index row names the case and dates the decision.
"""

from datetime import date
from pathlib import Path

from evals.capability.network import Network, Page, Rules
from evals.capability.pools_index import SUPREME_COURT, Index

ROWS = b"""<html><body><table>
<tr><th>R-</th><th>Date</th><th>Docket</th><th>Name</th></tr>
<tr><td>67</td><td>6/30/25</td><td>24-809</td>
<td><a href='/opinions/24pdf/606us2r67_8nka.pdf' title='Summary.'>Alder  v.
Birch</a></td></tr>
<tr><td>3</td><td>11/4/24</td><td>23-100</td>
<td><a href='/opinions/24pdf/23-100_q1w2.pdf'>Cedar, Inc. v. Dune</a></td></tr>
<tr><td>4</td><td>11/5/24</td><td>23-200</td>
<td><a href='/opinions/24pdf/23-200_e3r4.pdf'>Elm v. Fir</a></td></tr>
<tr><td>9</td><td>1/10/25</td><td>23-300</td>
<td><a href='/opinions/24pdf/23-300_t5y6.pdf'>Elm v. Fir</a></td></tr>
<tr><td>10</td><td>1/10/25</td><td>23-301</td>
<td><a href='/opinions/24pdf/23-301_u7i8.pdf'>Elm v. Fir</a></td></tr>
</table><p><a href='/opinions/24pdf/loose.pdf'>Loose link</a></p></body></html>"""


class SlipIndex(Index):
    def __init__(self, root: Path) -> None:
        super().__init__(Network(root, Rules((), frozenset())), date(2025, 12, 1))

    def source(self, url: str) -> Page:
        return Page(url, 200, {}, ROWS if url.endswith("/25") else b"<html></html>")


def test_each_opinion_is_named_by_its_index_row(tmp_path: Path) -> None:
    found = {c.url.rsplit("/", 1)[1]: c for c in SlipIndex(tmp_path).index_links("scotus")}
    first = found["606us2r67_8nka.pdf"]
    assert (first.kind, first.title, first.publisher, first.year) == (
        "pdf",
        "Alder v. Birch",
        SUPREME_COURT,
        "2025",
    )
    assert (found["23-100_q1w2.pdf"].title, found["23-100_q1w2.pdf"].year) == (
        "Cedar, Inc. v. Dune",
        "2024",
    )
    # A link outside a dated row stays a candidate, unnamed, as before.
    loose = found["loose.pdf"]
    assert (loose.title, loose.publisher, loose.year) == ("", "", "")


def test_a_case_name_two_opinions_share_in_one_year_names_neither(tmp_path: Path) -> None:
    found = {c.url.rsplit("/", 1)[1]: c for c in SlipIndex(tmp_path).index_links("scotus")}
    # Two 2025 opinions are both "Elm v. Fir", so neither can be named uniquely; the 2024 one can.
    assert found["23-300_t5y6.pdf"].title == found["23-301_u7i8.pdf"].title == ""
    assert (found["23-200_e3r4.pdf"].title, found["23-200_e3r4.pdf"].year) == ("Elm v. Fir", "2024")
