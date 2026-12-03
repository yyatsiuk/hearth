"""Open tables, ambiguous layouts and inline scripts, through the PDF reader."""

import pytest

from hearth.engine.pdf.reader import read_pdf
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf_outline_tables import resource


def _row(pdf: PdfBuilder, y: float, *fields: tuple[float, str], font: str = "helv") -> None:
    for x, text in fields:
        pdf.text(x, y, text, size=10, font=font)


def _read(pdf: PdfBuilder) -> str:
    doc = read_pdf(resource(pdf.build()))
    assert doc.status == "ok", doc.error
    return doc.markdown


@pytest.mark.parametrize("ruled", [False, True])
def test_open_grid_preserves_blanks_and_caption(ruled: bool) -> None:
    pdf = PdfBuilder().page()
    if ruled:
        for y in (68, 84, 138):
            pdf.line(65, y, 275, y)
    _row(pdf, 80, (72, "Quarry"), (165, "Winter"), (238, "Summer"))
    _row(pdf, 96, (72, "Granite"), (238, "14.8"))
    _row(pdf, 112, (72, "Slate"), (165, "8.5"), (238, "12.2"))
    _row(pdf, 128, (72, "Marble"), (165, "16.4"))
    pdf.text(65, 154, "Table 7. Quarry deliveries")
    md = _read(pdf)
    assert (
        "| Quarry | Winter | Summer |\n| --- | --- | --- |\n| Granite |  | 14.8 |\n"
        "| Slate | 8.5 | 12.2 |\n| Marble | 16.4 |  |\n\nTable 7. Quarry deliveries"
    ) in md


def test_grouped_header_and_shared_value_survive_horizontal_rules() -> None:
    pdf = PdfBuilder().page()
    for y in (60, 100, 165):
        pdf.line(60, y, 300, y)
    pdf.line(174, 78, 284, 78)
    _row(pdf, 76, (209, "Distance"))
    _row(pdf, 83, (65, "Route"))
    _row(pdf, 95, (182, "East"), (256, "West"))
    _row(pdf, 114, (65, "Blue"), (256, "39.2"))
    _row(pdf, 134, (65, "Yellow"), (182, "11.0"), (256, "12.0"))
    _row(pdf, 154, (65, "Green"), (220, "19.9"))
    md = _read(pdf)
    assert "| Route | Distance / East | Distance / West | Distance |" in md
    assert "| Blue |  | 39.2 |  |" in md
    assert "| Yellow | 11.0 | 12.0 |  |" in md
    assert "| Green |  |  | 19.9 |" in md


def test_prose_scripts_and_a_footnote_marker() -> None:
    pdf = PdfBuilder().page().text(72, 80, "Scale 10", size=10)
    pdf.text(110, 76, "20", size=7)
    pdf.text(72, 100, "x", size=10).text(77, 102.5, "2", size=7)
    pdf.text(72, 120, "Note", size=10).text(93, 116, "1", size=7)
    pdf.text(72, 142, "small", size=7).text(90, 142, " regular", size=10)
    md = _read(pdf)
    assert "10²⁰" in md and "x₂" in md and "Note¹" in md
    assert "small regular" in md


def test_undecidable_value_in_gutter_leaves_the_block_as_text() -> None:
    pdf = PdfBuilder().page()
    _row(pdf, 80, (75, "Layer"), (155, "East"), (255, "West"))
    _row(pdf, 92, (75, "Red"), (155, "17"), (255, "18"))
    _row(pdf, 104, (75, "Blue"), (205, "31"))
    _row(pdf, 116, (75, "Green"), (155, "23"), (255, "24"))
    md = _read(pdf)
    assert "| ---" not in md and "31" in md


@pytest.mark.parametrize(
    ("heading", "fields", "font"),
    [
        ("Figure 6 — Trace key", ("Channel", "First", "Last"), "helv"),
        ("Contents", ("Chapter", "Part", "Page"), "helv"),
        ("References", ("Work", "Volume", "Year"), "helv"),
        ("Instructions", ("Step", "Slot", "Cost"), "cour"),
        ("Calculation", ("Term", "Left", "Right"), "helv"),
        ("List", ("Item", "Due", "Count"), "helv"),
    ],
)
def test_aligned_non_tables(heading: str, fields: tuple[str, ...], font: str) -> None:
    pdf = PdfBuilder().page().text(65, 60, heading, size=10)
    labels = {
        "References": ("[1] Lane", "[2] Rowan", "[3] Pine"),
        "Contents": ("First ........", "Second ........", "Third ........"),
        "List": ("1. Gather", "2. Move", "3. Count"),
        "Calculation": ("x =", "y =", "z ="),
    }.get(heading, ("Red", "Green", "Blue"))
    xs = (70, 165, 238)
    _row(pdf, 80, *zip(xs, fields, strict=True), font=font)
    for i, label in enumerate(labels):
        _row(pdf, 92 + 12 * i, (70, label), (165, str(i + 10)), (238, str(i + 20)), font=font)
    md = _read(pdf)
    assert "| ---" not in md
    assert labels[-1].split()[0] in md and "22" in md


def test_coarse_vertical_divisions_do_not_merge_distinct_measures() -> None:
    pdf = PdfBuilder().page()
    for y in (68, 84, 100, 116):
        pdf.line(65, y, 300, y)
    pdf.line(146, 68, 146, 116)
    for y, a, b, c in [
        (80, "Place", "East", "West"),
        (96, "Here", "14", "15"),
        (112, "There", "16", "17"),
    ]:
        _row(pdf, y, (70, a), (160, b), (240, c))
    md = _read(pdf)
    assert "| East West |" not in md and "17" in md


def test_uncaptioned_open_grid_and_captioned_text_grid() -> None:
    pdf = PdfBuilder().page()
    _row(pdf, 70, (70, "Season"), (165, "Large"), (238, "Small"))
    _row(pdf, 84, (70, "First"), (165, "31"), (238, "18"))
    _row(pdf, 98, (70, "Last"), (165, "21"), (238, "19"))
    pdf.page().text(70, 60, "Table 9. Storage")
    _row(pdf, 80, (70, "Part"), (165, "Location"))
    _row(pdf, 94, (70, "Handle"), (165, "Attic"))
    _row(pdf, 108, (70, "Hinge"), (165, "Shed"))
    md = _read(pdf)
    assert "| Last | 21 | 19 |" in md
    assert "Table 9. Storage\n\n| Part | Location |" in md
    assert "| Hinge | Shed |" in md


def test_tight_figure_axes_and_two_columns_between_rules_stay_text() -> None:
    pdf = PdfBuilder().page()
    for y in (68, 84, 136):
        pdf.line(65, y, 520, y)
    _row(pdf, 80, (70, "Observations"), (280, "Discussion"))
    for i, (left, right) in enumerate(
        [
            ("Fog covers", "The crew waited"),
            ("the river bank", "inside the boat"),
            ("until sunrise.", "near the pier."),
        ]
    ):
        _row(pdf, 96 + i * 12, (70, left), (280, right))
    pdf.page()
    _row(pdf, 80, (70, "Panel"), (165, "Start"), (238, "End"))
    _row(pdf, 94, (70, "Lower"), (165, "4"), (238, "7"))
    _row(pdf, 108, (70, "Upper"), (165, "5"), (238, "9"))
    pdf.line(60, 114, 260, 70)
    md = _read(pdf)
    assert "| ---" not in md and "Upper" in md and "Fog covers" in md


def test_marked_expression_and_footnote_definition() -> None:
    pdf = PdfBuilder().page().text(72, 80, "x", size=10).text(77, 76, "n-1", size=7)
    pdf.text(72, 105, "2", size=7).text(77, 109, "Detailed counts.", size=10)
    md = _read(pdf)
    assert "x<sup>n-1</sup>" in md and "²" in md and "Detailed counts." in md


def test_one_rule_under_header_and_caption_in_left_page_column() -> None:
    pdf = PdfBuilder().page()
    pdf.text(65, 60, "Table 3. Kiln readings", size=10)
    _row(pdf, 80, (70, "Kiln"), (151, "Low"), (214, "High"))
    pdf.line(65, 84, 252, 84)
    _row(pdf, 94, (70, "Outer"), (151, "10"), (214, "17"))
    _row(pdf, 108, (70, "Inner"), (151, "11"), (214, "22"))
    pdf.text(335, 60, "Field notes", size=14).text(335, 85, "Wind moved across the pond.")
    md = _read(pdf)
    assert "Table 3. Kiln readings\n\n| Kiln | Low | High |" in md
    assert md.index("| Inner | 11 | 22 |") < md.index("Field notes")


def test_thousands_group_is_not_split_to_fill_a_header() -> None:
    pdf = PdfBuilder().page()
    _row(pdf, 80, (70, "Site"), (165, "I"), (179, "II"))
    _row(pdf, 94, (70, "Port"), (165, "1 000"))
    _row(pdf, 108, (70, "Vale"), (165, "3 200"))
    md = _read(pdf)
    assert "1 000" in md and "3 200" in md and "| ---" not in md


def test_equal_size_super_and_subscript_on_one_base() -> None:
    pdf = PdfBuilder().page()
    pdf.text(72, 80, "x", size=10).text(77, 77, "2", size=7).text(77, 82, "3", size=7)
    pdf.text(72, 100, "10", size=10).text(83, 96, "-", size=7, font="tiro")
    pdf.text(85.4, 96, "20", size=7)
    md = _read(pdf)
    assert "x²₃" in md and "10⁻²⁰" in md


def test_column_major_text_with_an_empty_value() -> None:
    pdf = PdfBuilder().page().text(70, 60, "Table 2. Measured widths")
    pdf.text(70, 90, "Batch\nCyan\nEcru\nCopper", size=10)
    pdf.text(166, 90, "Short\n12", size=10).text(166, 126, "19", size=10)
    pdf.text(230, 90, "Long\n20\n32\n42", size=10)
    md = _read(pdf)
    assert "| Cyan | 12 | 20 |\n| Ecru |  | 32 |\n| Copper | 19 | 42 |" in md


def test_rule_below_header_is_not_the_top_of_a_second_table() -> None:
    pdf = PdfBuilder().page()
    _row(pdf, 80, (70, "Kiln"), (151, "Low"), (214, "High"))
    for i, name in enumerate(("Ash", "Elm", "Oak", "Pine")):
        _row(pdf, 94 + i * 14, (70, name), (151, str(i + 2)), (214, str(i + 6)))
    for y in (84, 98, 112, 126, 140):
        pdf.line(65, y, 252, y)
    md = _read(pdf)
    assert "| Kiln | Low | High |\n| --- | --- | --- |\n| Ash | 2 | 6 |" in md


def test_data_without_column_names_does_not_promote_the_first_row() -> None:
    pdf = PdfBuilder().page()
    for i, metal in enumerate(("Copper", "Tin", "Iron")):
        _row(pdf, 80 + i * 14, (70, metal), (151, str(i + 2)), (214, str(i + 6)))
    assert "| ---" not in _read(pdf)


def test_adjacent_article_does_not_become_a_column_of_measurements() -> None:
    pdf = PdfBuilder().page().text(70, 60, "Table 8. Inspections")
    pdf.text(70, 90, "Batch\nCyan\nEcru\nCopper", size=10)
    pdf.text(165, 90, "Range\n12\n13\n19", size=10)
    pdf.text(330, 90, "Discussion\nWe saw fog.\nThen rain.\nIt cleared.", size=10)
    md = _read(pdf)
    assert "| Discussion" not in md and "It cleared." in md


def test_fig_caption_vetoes_framed_numeric_legend() -> None:
    pdf = PdfBuilder().page().text(70, 60, "Fig. 8 Legend")
    for y in (69, 85, 118):
        pdf.line(65, y, 252, y)
    _row(pdf, 80, (70, "Hue"), (151, "Start"), (214, "End"))
    _row(pdf, 94, (70, "Amber"), (151, "9"), (214, "17"))
    _row(pdf, 108, (70, "Cyan"), (151, "12"), (214, "18"))
    assert "| ---" not in _read(pdf)


def test_group_underline_belongs_to_its_own_header_level() -> None:
    pdf = PdfBuilder().page()
    for y in (60, 124, 160):
        pdf.line(65, y, 400, y)
    pdf.line(150, 80, 400, 80).line(150, 100, 323, 100).line(339, 100, 395, 100)
    _row(pdf, 76, (258, "Distance"))
    _row(pdf, 96, (220, "Coast"), (354, "Inland"))
    _row(pdf, 118, (70, "Path"), (173, "East"), (294, "West"), (355, "Lake"))
    _row(pdf, 138, (70, "Blue"), (173, "10"), (294, "17"), (355, "18"))
    _row(pdf, 152, (70, "Green"), (173, "11"), (294, "16"), (355, "21"))
    md = _read(pdf)
    assert (
        "| Path | Distance / Coast / East | Distance / Coast / West | Distance / Inland / Lake |"
        in md
    )


def test_adjacent_script_runs_in_different_fonts_form_one_script() -> None:
    pdf = PdfBuilder().page().text(72, 80, "q", size=10)
    pdf.text(77.6, 76, "z", size=7, font="tiro").text(80.75, 76, "-", size=7)
    pdf.text(83.1, 76, "k", size=7, font="tiro")
    pdf.text(72, 100, "r", size=10).text(75.4, 102.5, "(8", size=7)
    pdf.text(81.65, 102.5, "k", size=7, font="tiro").text(85.2, 102.5, "-3)", size=7)
    md = _read(pdf)
    assert "q<sup>z-k</sup>" in md and "r<sub>(8k-3)</sub>" in md
