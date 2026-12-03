"""A drawn separator is not necessarily a column boundary or a row boundary."""

from hearth.answers.passages.select import select
from hearth.engine.pdf.reader import read_pdf
from tests.support.pdf_builder import PdfBuilder
from tests.unit.engine.test_pdf_outline_tables import resource


def test_wrapped_headers_follow_their_horizontal_positions() -> None:
    pdf = PdfBuilder().page()
    pdf.text(60, 60, "Table 3. Monthly readings")
    pdf.text(125, 82, "First\nindex", size=10)
    pdf.text(195, 91, "First\nrate", size=10)
    pdf.text(265, 82, "Second\nindex", size=10)
    for y, row in ((130, ("April", "123", "7.2", "130")), (148, ("May", "125", "9.2", "134"))):
        for x, value in zip((60, 125, 195, 265), row, strict=True):
            pdf.text(x, y, value, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "|  | First index | First rate | Second index |" in md
    assert "| May | 125 | 9.2 | 134 |" in md


def test_rules_starting_below_first_data_row_keep_it_under_the_real_header() -> None:
    pdf = PdfBuilder().page()
    for y, row in (
        (90, ("", "2025 (kg)", "2024 (kg)")),
        (111, ("Five", "101", "91")),
        (132, ("Ten", "202", "180")),
        (153, ("Twenty", "311", "277")),
    ):
        for x, value in zip((60, 180, 270), row, strict=True):
            if value:
                pdf.text(x, y, value, size=10)
    for y in (118, 139, 160):
        pdf.line(55, y, 340, y)
    pdf.line(170, 118, 170, 160).line(260, 118, 260, 160)
    md = read_pdf(resource(pdf.build())).markdown
    assert "|  | 2025 (kg) | 2024 (kg) |\n| --- | --- | --- |\n| Five | 101 | 91 |" in md
    assert "| Twenty | 311 | 277 |" in md


def test_ambiguous_grid_keeps_physical_rows_and_warns() -> None:
    pdf = PdfBuilder().page().text(60, 60, "Table 4. Capacities")
    for y, row in (
        (80, ((60, "Site"), (160, "East"), (240, "West"))),
        (94, ((60, "Ash"), (160, "14"), (240, "28"))),
        (108, ((60, "Elm"), (204, "46"))),
    ):
        for x, value in row:
            pdf.text(x, y, value, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "columns could not be aligned" in md.lower() and "| ---" not in md
    lines = [" ".join(line.split()) for line in md.splitlines()]
    assert "Site East West" in lines and "Ash 14 28" in lines and "Elm 46" in lines


def test_caption_inside_frame_is_above_the_real_header() -> None:
    pdf = PdfBuilder().page()
    for y in (60, 85, 115, 140, 165):
        pdf.line(55, y, 420, y)
    pdf.line(145, 60, 145, 165)
    for y, row in [
        (77, ((60, "Parts shipped"), (370, "Table A1"))),
        (105, ((155, "Small"), (260, "Medium"), (355, "Large"))),
        (130, ((60, "Today"), (155, "West"), (260, "North"), (355, "South"))),
        (155, ((60, "Next"), (155, "South"), (260, "West"), (355, "North"))),
    ]:
        for x, value in row:
            pdf.text(x, y, value, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "|  | Small | Medium | Large |" in md
    assert "| Today | West | North | South |" in md


def test_repeated_complete_records_inside_one_band_stay_separate() -> None:
    pdf = PdfBuilder().page()
    for y in (60, 85, 115, 150, 190):
        pdf.line(55, y, 390, y)
    for y, row in (
        (77, ("Totals", "", "Table A2")),
        (104, ("Site", "Small", "Large")),
        (129, ("Ash", "North", "South")),
        (142, ("Elm", "West", "East")),
        (179, ("Yew", "NW", "NE")),
    ):
        for x, value in zip((65, 155, 265), row, strict=True):
            if value:
                pdf.text(x, y, value, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "| Ash | North | South |\n| Elm | West | East |" in md


def test_a_drawn_table_keeps_text_markers_among_numeric_records() -> None:
    pdf = PdfBuilder().page()
    for y in (50, 95, 120, 145, 170, 195):
        pdf.line(55, y, 350, y)
    for x in (140, 225):
        pdf.line(x, 50, x, 195)
    for y, row in (
        (70, ("", "First\nindex", "Second\nindex")),
        (111, ("North", "101", "91")),
        (136, ("South", "202", "180")),
        (161, ("West", "77", "N/A")),
        (186, ("East", "161", "111")),
    ):
        for x, value in zip((60, 160, 245), row, strict=True):
            if value:
                pdf.text(x, y, value, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "| West | 77 | N/A |\n| East | 161 | 111 |" in md


def test_focused_fallback_keeps_the_warning_header_and_whole_selected_row() -> None:
    pdf = PdfBuilder().page()
    for y, fields in [
        (40, ((50, "Table 3. Recorded totals"),)),
        (57, ((55, "Bench"), (175, "Lower"), (270, "Upper"))),
    ] + [
        (
            75 + 15 * i,
            (
                (55, "Larch" if i == 27 else f"Bench {i}"),
                (220 if i == 26 else 175, str(2310 + i)),
                (270, str(1200 + i)),
            ),
        )
        for i in range(38)
    ]:
        for x, value in fields:
            pdf.text(x, y, value, size=10)
    doc = read_pdf(resource(pdf.build()))
    excerpt = select(doc.markdown, "Larch", 330)
    text = " ".join(excerpt.text.split())
    assert "Columns could not be aligned." in text
    assert "Bench Lower Upper" in text and "Larch 2337 1227" in text


def test_header_and_first_record_inside_same_ruled_band() -> None:
    pdf = PdfBuilder().page()
    for y in (48, 125, 149, 173):
        pdf.line(55, y, 355, y)
    for x in (155, 250):
        pdf.line(x, 48, x, 173)
    pdf.text(60, 67, "Annual pay")
    for y, fields in (
        (95, ("", "2025 (kg)", "2024 (kg)")),
        (116, ("Staff", "135", "131")),
        (140, ("Services", "17", "15")),
        (164, ("Pensions", "23", "22")),
    ):
        for x, field in zip((60, 180, 270), fields, strict=True):
            if field:
                pdf.text(x, y, field, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "|  | 2025 (kg) | 2024 (kg) |\n| --- | --- | --- |\n| Staff | 135 | 131 |" in md


def test_wrapped_cells_in_one_captioned_record_stay_together() -> None:
    pdf = PdfBuilder().page()
    for y in (55, 80, 105, 160, 180):
        pdf.line(50, y, 335, y)
    pdf.text(60, 72, "Shipments").text(280, 72, "Table A3")
    for x, label, wrapped in (
        (135, "Western", "Amber\nolive\noil"),
        (240, "Eastern", "Blue\ngreen\npaint"),
    ):
        pdf.text(x, 97, label, size=10).text(x, 122, wrapped, size=10)
    pdf.text(60, 122, "Order\ncontents", size=10)
    pdf.text(60, 175, "Next").text(135, 175, "Cloth").text(240, 175, "Glass")
    md = read_pdf(resource(pdf.build())).markdown
    assert "| Order contents | Amber olive oil | Blue green paint |" in md


def test_centered_amounts_keep_both_lines_of_their_row_label() -> None:
    pdf = PdfBuilder().page()
    for x, label in ((180, "2025 (kg)"), (260, "2024 (kg)")):
        pdf.text(x, 70, label, size=10)
    for y, label, a, b in ((92, "Local", "91", "85"), (116, "Foreign", "39", "43")):
        pdf.text(60, y, label, size=10).text(60, y + 10, "sales", size=10)
        pdf.text(180, y + 5, a, size=10).text(260, y + 5, b, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "| Local sales | 91 | 85 |" in md and "| Foreign sales | 39 | 43 |" in md


def test_separate_boxes_keep_intervening_section_outside_both_tables() -> None:
    pdf = PdfBuilder().page()
    for top in (55, 155):
        for y in (top, top + 18, top + 36):
            pdf.line(60, y, 280, y)
        for x in (60, 145, 280):
            pdf.line(x, top, x, top + 36)
        for y, fields in ((top + 14, ("Name", "Quantity")), (top + 32, ("Flax", "9"))):
            for x, field in zip((65, 152), fields, strict=True):
                pdf.text(x, y, field, size=10)
    pdf.text(60, 135, "The next independent set of measurements", size=12)
    md = read_pdf(resource(pdf.build())).markdown
    assert md.count("| Name | Quantity |") == 2
    assert "\n\nThe next independent set of measurements\n\n" in md


def test_text_marker_and_following_record_stay_under_unruled_dates() -> None:
    pdf = PdfBuilder().page()
    for y, fields in (
        (75, ("", "2025 (kg)", "2024 (kg)")),
        (93, ("Ash", "14", "30")),
        (109, ("Elm", "18", "45")),
        (125, ("Fir", "19", "N/A")),
        (141, ("Oak", "21", "23")),
    ):
        for x, field in zip((55, 175, 260), fields, strict=True):
            if field:
                pdf.text(x, y, field, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "| Fir | 19 | N/A |\n| Oak | 21 | 23 |" in md


def test_shifted_amount_cannot_become_part_of_the_row_label() -> None:
    pdf = PdfBuilder().page()
    for y, fields in (
        (75, ((175, "2025 (kg)"), (260, "2024 (kg)"))),
        (93, ((55, "Ash"), (175, "14"), (260, "30"))),
        (109, ((55, "Elm"), (175, "18"), (260, "45"))),
        (125, ((55, "Fir"), (151, "19"), (260, "52"))),
    ):
        for x, field in fields:
            pdf.text(x, y, field, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "Fir 19 52" in md and "Columns could not be aligned." in md


def test_header_just_above_frame_labels_the_first_record() -> None:
    pdf = PdfBuilder().page()
    for y in (75, 99, 123, 147):
        pdf.line(50, y, 345, y)
    for x in (140, 235):
        pdf.line(x, 75, x, 147)
    for y, row in (
        (68, ("Site", "2025 (kg)", "2024 (kg)")),
        (90, ("Ash", "14", "30")),
        (114, ("Elm", "18", "45")),
        (138, ("Fir", "19", "52")),
    ):
        for x, field in zip((55, 175, 260), row, strict=True):
            pdf.text(x, y, field, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "| Site | 2025 (kg) | 2024 (kg) |\n| --- | --- | --- |\n| Ash | 14 | 30 |" in md


def test_captioned_grid_cannot_invent_an_empty_column_below_a_name() -> None:
    pdf = PdfBuilder().page()
    for y in (55, 80, 104, 129, 154):
        pdf.line(50, y, 340, y)
    pdf.text(55, 71, "Shipments").text(285, 71, "Table 2")
    for y, fields in (
        (96, ((95, "Site"), (175, "First"), (260, "Second"))),
        (120, ((59, "Ash"), (175, "14"), (260, "30"))),
        (144, ((59, "Elm"), (175, "18"), (260, "45"))),
    ):
        for x, field in fields:
            pdf.text(x, y, field, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "Site First Second" in md and "Columns could not be aligned." in md and "Ash 14 30" in md


def test_frame_cannot_separate_a_field_diagram_from_its_labels() -> None:
    pdf = PdfBuilder().page()
    for y in (50, 72, 94, 116):
        pdf.line(55, y, 230, y)
    for x in (55, 130, 230):
        pdf.line(x, 50, x, 116)
    for y, fields in (
        (66, ("0x80", "src", "Load src")),
        (88, ("0x81", "dst", "Store dst")),
        (110, ("0x83", "src", "Clear src")),
    ):
        for x, text in zip((60, 145, 233), fields, strict=True):
            pdf.text(x, y, text, size=10)
    md = read_pdf(resource(pdf.build())).markdown
    assert "| ---" not in md
    assert all(
        line in md for line in ("0x80 src Load src", "0x81 dst Store dst", "0x83 src Clear src")
    )
