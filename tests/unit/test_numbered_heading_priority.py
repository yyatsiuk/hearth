"""A section number and title identify its child material as part of the reference."""

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.numbered_heading import numbered_heading
from hearth.answers.passages.select import select


def test_quoted_rule_keeps_its_children_and_leaves_room_for_other_query_terms() -> None:
    manual = (
        "# Book\n\n## 4.7.2 Outlet shims\n\nFace the punched mark inward."
        "\n\n### Calibration\n\n- Keep a spare pin."
        "\n\n```config\nload = 73\n```"
        "\n\n## 14.7.2 Outlet shims\n\nStore them in a blue tray."
        "\n\n## Warehouse\n\nThe inventory register identifies the shipment envelope."
        "\n\n## Bulk material\n\n" + "Polish the bore. " * 200
    )
    query = "Under 4.7.2 Outlet shims, which rules apply, and where is the inventory register?"
    text = select(manual, query, 600).text
    assert "punched mark" in text and "Keep a spare pin." in text and "load = 73" in text
    assert "inventory register identifies the shipment envelope" in text


def test_a_number_or_a_shared_title_cannot_identify_a_rule_alone() -> None:
    page = blocks(
        "## 4.7.2 Outlet shims\n\nKeep dry.\n\n## 4.7.20 Inlet shims\n\nGrease them.", 1000
    )
    for query in ("4.7.2 Inlet shims", "4.7.20 Outlet shims", "Outlet shims", "4.7.2 shims"):
        assert numbered_heading(page, query) is None


def test_oversized_numbered_rule_leaves_a_matching_value_near_its_end_eligible() -> None:
    packing = "\n\n".join(
        f"Keep the wrapping around part {i} until installation." for i in range(26)
    )
    page = (
        "# Manual\n\n## 4.2 Overload control\n\n"
        + packing
        + "\n\nThe overload control fuse trips at 19 amps.\n\n## Labels\n\nReplace worn labels."
    )
    assert "19 amps" in select(page, "4.2 Overload control fuse", 520).text
