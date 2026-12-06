import json
from datetime import UTC, datetime

import pytest

from hearth.engine.adapters.arxiv import Paper, citing_url, paper, parse
from hearth.engine.direct.client import RawResource
from hearth.engine.pdf.reader import PDF_PAGE_CAP
from hearth.models import ScrapeOptions
from hearth.output.render import render_document
from tests.support.pdf_builder import PdfBuilder

ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry><title>Attention Is All You Need</title>
<summary>The dominant sequence transduction models are recurrent.</summary>
<published>2017-06-12T17:57:34Z</published><updated>2023-08-02T00:41:18Z</updated>
<author><name>Ashish Vaswani</name></author><author><name>Noam Shazeer</name></author>
<arxiv:primary_category term="cs.CL"/></entry></feed>"""

HTML = b"""<html><body><nav>arXiv menu</nav><article class="ltx_document">
<h1 class="ltx_title ltx_title_document">Attention Is All You Need</h1>
<div class="ltx_authors"><span>Ashish Vaswani</span><div class="ltx_note">Google</div></div>
<div class="ltx_abstract"><h6>Abstract</h6><p>The dominant sequence transduction models.</p></div>
<section><h2>1 Introduction</h2><p>Attention weights
<math alttext="h_{t}"><semantics><mi>h</mi>
<annotation encoding="application/x-tex">h_{t}</annotation></semantics></math>
connect positions.</p><figure><img src="x1.png" alt="Architecture"/>
<figcaption>Figure 1: The Transformer model architecture.</figcaption></figure></section>
</article></body></html>"""


def _raw(url: str, body: bytes) -> RawResource:
    return RawResource(url, url, 200, {}, body, datetime.now(UTC))


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://arxiv.org/abs/1706.03762", Paper("1706.03762")),
        ("https://arxiv.org/pdf/2309.06180v1", Paper("2309.06180", "v1", pdf=True)),
        ("https://arxiv.org/html/2309.06180v1/", Paper("2309.06180", "v1")),
        ("https://arxiv.org/abs/hep-th/9901001", Paper("hep-th/9901001")),
        ("https://arxiv.org/list/cs.CL/recent", None),
        ("https://example.com/abs/1706.03762", None),
    ],
)
def test_arxiv_urls_name_one_paper(url: str, expected: Paper | None) -> None:
    assert paper(url) == expected


def test_paper_reads_metadata_full_text_math_figures_and_citations() -> None:
    item = Paper("1706.03762")
    work = {"id": "https://openalex.org/W1", "cited_by_count": 136431}
    citing = {
        "results": [
            {
                "title": "BERT",
                "publication_year": 2018,
                "cited_by_count": 77072,
                "doi": "https://doi.org/10.48550/arxiv.1810.04805",
            }
        ]
    }
    # Stored URLs come back re-encoded; matching must not depend on the exact query string.
    resources = [
        _raw(item.metadata_url, ATOM),
        _raw(item.html_url, HTML),
        _raw(item.work_url.replace(",", "%2C"), json.dumps(work).encode()),
        _raw(citing_url("W1").replace("cites:", "cites%3A"), json.dumps(citing).encode()),
    ]
    doc = parse("https://arxiv.org/abs/1706.03762", resources, ScrapeOptions())
    markdown = doc.markdown
    assert markdown.startswith("# Attention Is All You Need")
    assert "Authors: Ashish Vaswani, Noam Shazeer" in markdown
    assert "Submitted: 2017-06-12 · Updated: 2023-08-02" in markdown
    # The metadata gives title, authors and abstract once; the HTML copies are removed.
    assert markdown.count("dominant sequence transduction") == 1 and "Google" not in markdown
    assert "arXiv menu" not in markdown and "## 1 Introduction" in markdown
    assert "h<sub>t</sub>" in markdown
    assert "Figure 1: The Transformer model architecture." in markdown
    # Citations come before the full text, inside the first page of tool output.
    assert markdown.index("## Cited by (136431 works") < markdown.index("## 1 Introduction")
    # Every line says which way the citation runs: a grep hit on one of them was taken for
    # an entry in the paper's own reference list.
    assert "not this paper's reference list" in markdown
    assert (
        "- Cited by: [BERT](https://doi.org/10.48550/arxiv.1810.04805) (2018, 77072 citations)"
        in markdown
    )


# The author block, numbers set as math and display equations, as LaTeXML emits them.
AUTHORS_AND_EQUATIONS = b"""<html><body><article class="ltx_document">
<div class="ltx_authors"><span class="ltx_creator ltx_role_author">
<span class="ltx_personname">Ashish Vaswani</span><span class="ltx_note ltx_role_thanks">
<sup class="ltx_note_mark">&#8224;</sup><span class="ltx_note_outer">
<span class="ltx_note_content">
<sup class="ltx_note_mark">&#8224;</sup><span class="ltx_note_type">thanks: </span>
Equal contribution.
Listing order is random.</span></span></span>
<span class="ltx_author_notes"><span class="ltx_contact ltx_role_affiliation">Google Brain
</span></span>
</span><span class="ltx_creator ltx_role_author"><span class="ltx_personname">Noam Shazeer
<span class="ltx_note ltx_role_footnotemark"><sup class="ltx_note_mark">1</sup>
<span class="ltx_note_outer">
<span class="ltx_note_content"><sup class="ltx_note_mark">1</sup>
<span class="ltx_note_type">footnotemark: </span>
<span class="ltx_tag ltx_tag_note">1</span></span></span></span></span></span></div>
<section><h2>6 Results</h2><p>Training took
<math alttext="3.5"><semantics><mn>3.5</mn>
<annotation encoding="application/x-tex">3.5</annotation>
</semantics></math> days on <math alttext="8"><semantics><mn>8</mn>
<annotation encoding="application/x-tex">8</annotation></semantics></math> P100 GPUs, with
<math alttext="d_{k}"><semantics><mi>d</mi>
<annotation encoding="application/x-tex">d_{k}</annotation>
</semantics></math> fixed.</p>
<table id="S3.E1" class="ltx_equation ltx_eqn_table"><tbody>
<tr class="ltx_equation ltx_eqn_row ltx_align_baseline">
<td class="ltx_eqn_cell ltx_eqn_center_padleft"></td>
<td class="ltx_eqn_cell ltx_align_center">
<math alttext="\\mathrm{FFN}(x)=\\max(0,xW_{1})" display="block">
<semantics><mi>x</mi>
<annotation encoding="application/x-tex">\\mathrm{FFN}(x)=\\max(0,xW_{1})</annotation>
</semantics></math></td><td class="ltx_eqn_cell ltx_eqn_center_padright"></td>
<td rowspan="1" class="ltx_eqn_cell ltx_eqn_eqno ltx_align_middle ltx_align_right">
<span class="ltx_tag ltx_tag_equation ltx_align_right">(2)</span></td></tr></tbody></table>
<table class="ltx_equationgroup ltx_eqn_align ltx_eqn_table">
<tbody><tr class="ltx_equation ltx_eqn_row ltx_align_baseline">
<td class="ltx_eqn_cell ltx_eqn_center_padleft"></td>
<td class="ltx_td ltx_align_right ltx_eqn_cell">
<math alttext="\\displaystyle\\mathrm{MultiHead}(Q)">
<semantics><mi>Q</mi>
<annotation encoding="application/x-tex">\\displaystyle\\mathrm{MultiHead}(Q)</annotation>
</semantics></math></td>
<td class="ltx_td ltx_align_left ltx_eqn_cell">
<math alttext="\\displaystyle=\\mathrm{Concat}(h)W^{O}">
<semantics><mi>W</mi>
<annotation encoding="application/x-tex">\\displaystyle=\\mathrm{Concat}(h)W^{O}</annotation>
</semantics></math></td><td class="ltx_eqn_cell ltx_eqn_center_padright"></td></tr></tbody>
<tbody><tr class="ltx_equation ltx_eqn_row ltx_align_baseline">
<td class="ltx_eqn_cell ltx_eqn_center_padleft"></td>
<td class="ltx_td ltx_align_right ltx_eqn_cell">
<math alttext="\\displaystyle\\mathrm{head_{i}}">
<semantics><mi>h</mi>
<annotation encoding="application/x-tex">\\displaystyle\\mathrm{head_{i}}</annotation>
</semantics></math></td>
<td class="ltx_td ltx_align_left ltx_eqn_cell">
<math alttext="\\displaystyle=\\mathrm{Attention}(QW_{i})">
<semantics><mi>A</mi>
<annotation encoding="application/x-tex">\\displaystyle=\\mathrm{Attention}(QW_{i})</annotation>
</semantics></math></td><td class="ltx_eqn_cell ltx_eqn_center_padright"></td></tr></tbody>
</table></section></article></body></html>"""

CATEGORIES = ATOM.replace(
    b'<arxiv:primary_category term="cs.CL"/>',
    b'<category term="cs.CL"/><category term="cs.LG"/><arxiv:primary_category term="cs.CL"/>'
    b"<arxiv:comment>15 pages, 5 figures</arxiv:comment>",
)


def _paper(url: str, *extra: RawResource) -> str:
    item = paper(url)
    assert item is not None
    resources = [_raw(item.metadata_url, CATEGORIES), *extra]
    return parse(url, resources, ScrapeOptions()).markdown


def test_header_names_every_subject_and_links_the_arxiv_doi() -> None:
    # paper-arxiv-abs-attention: the abstract page's Subjects cell and its arXiv-issued DOI.
    markdown = _paper("https://arxiv.org/abs/1706.03762")
    assert "Subjects: Computation and Language (cs.CL); Machine Learning (cs.LG)" in markdown
    assert "Comments: 15 pages, 5 figures" in markdown
    assert "(https://doi.org/10.48550/arXiv.1706.03762)" in markdown


def test_author_notes_are_kept_without_affiliations_or_empty_marks() -> None:
    # pdf-arxiv-attention: "Equal contribution. Listing order is random." is an author note.
    html = _raw(Paper("1706.03762").html_url, AUTHORS_AND_EQUATIONS)
    markdown = _paper("https://arxiv.org/abs/1706.03762", html)
    assert "## Author notes\n\n- Equal contribution. Listing order is random." in markdown
    assert "footnotemark" not in markdown and "thanks:" not in markdown
    assert "Google Brain" not in markdown and "Noam Shazeer\n" not in markdown


def test_numbers_set_as_math_read_as_text() -> None:
    # pdf-arxiv-attention: "Training took 3.5 days on 8 P100 GPUs" is typeset as $3.5$ and $8$.
    html = _raw(Paper("1706.03762").html_url, AUTHORS_AND_EQUATIONS)
    markdown = _paper("https://arxiv.org/abs/1706.03762", html)
    assert "Training took 3.5 days on 8 P100 GPUs, with d<sub>k</sub> fixed." in markdown


def test_display_equations_are_math_blocks_not_table_cells() -> None:
    html = _raw(Paper("1706.03762").html_url, AUTHORS_AND_EQUATIONS)
    markdown = _paper("https://arxiv.org/abs/1706.03762", html)
    assert "\n\n$$\n\\mathrm{FFN}(x)=\\max(0,xW_{1}) \\tag{2}\n$$\n\n" in markdown
    assert (
        "\n\n$$\n\\displaystyle\\mathrm{MultiHead}(Q) "
        "\\displaystyle=\\mathrm{Concat}(h)W^{O}\n$$\n\n"
        "$$\n\\displaystyle\\mathrm{head_{i}} \\displaystyle=\\mathrm{Attention}(QW_{i})\n$$"
    ) in markdown
    assert "<br>" not in markdown and "|" not in markdown


@pytest.mark.slow
def test_a_pdf_link_reads_the_pdf_and_an_abstract_link_reads_the_html() -> None:
    item = paper("https://arxiv.org/pdf/1706.03762")
    assert item is not None and item.pdf and item.text_url == item.pdf_url
    abstract = paper("https://arxiv.org/abs/1706.03762")
    assert abstract is not None and not abstract.pdf and abstract.text_url == abstract.html_url
    body = PdfBuilder().page().text(72, 72, "Text read from the PDF edition.").build()
    html = _raw(item.html_url, HTML)
    pdf = RawResource(
        item.pdf_url,
        item.pdf_url,
        200,
        {"content-type": "application/pdf"},
        body,
        datetime.now(UTC),
    )
    resources = [_raw(item.metadata_url, CATEGORIES), html, pdf]
    doc = parse("https://arxiv.org/pdf/1706.03762", resources, ScrapeOptions())
    assert "Text read from the PDF edition." in doc.markdown
    assert "## 1 Introduction" not in doc.markdown
    # An asked-for PDF is not the fallback for a paper without an HTML edition.
    assert "arxiv_pdf_only" not in doc.diagnostics.warnings
    fallback = parse("https://arxiv.org/abs/1706.03762", [resources[0], pdf], ScrapeOptions())
    assert "arxiv_pdf_only" in fallback.diagnostics.warnings
    assert "[HTML](" not in fallback.markdown


@pytest.mark.slow
def test_a_long_arxiv_pdf_says_which_pages_were_read() -> None:
    item = paper("https://arxiv.org/pdf/1706.03762")
    assert item is not None
    builder = PdfBuilder()
    for number in range(1, PDF_PAGE_CAP + 3):
        builder.page().text(72, 72, f"Text on page {number}.")
    pdf = RawResource(
        item.pdf_url,
        item.pdf_url,
        200,
        {"content-type": "application/pdf"},
        builder.build(),
        datetime.now(UTC),
    )
    resources = [_raw(item.metadata_url, CATEGORIES), pdf]

    doc = parse("https://arxiv.org/pdf/1706.03762", resources, ScrapeOptions())

    # The paper's header is the adapter's, but the reader must still learn the PDF was cut.
    assert "pdf_partial" in doc.diagnostics.warnings
    assert doc.meta["pdf_pages"] == str(PDF_PAGE_CAP + 2)
    assert f"Text on page {PDF_PAGE_CAP}." in doc.markdown
    assert f"Text on page {PDF_PAGE_CAP + 1}." not in doc.markdown
    assert f"only pages 1-{PDF_PAGE_CAP} of {PDF_PAGE_CAP + 2} were read" in render_document(doc)

    later = parse(
        "https://arxiv.org/pdf/1706.03762", resources, ScrapeOptions(first_page=PDF_PAGE_CAP + 1)
    )
    assert f"Text on page {PDF_PAGE_CAP + 2}." in later.markdown
