"""A setting's declaration defines the bounds of its explanation."""

import pytest

from hearth.passage_blocks import blocks
from hearth.passage_settings import setting_passage
from hearth.passages import select

_OTHER = "\n\n## Inventory\n\n" + "Spare parts come in a wooden crate. " * 90


@pytest.mark.parametrize(
    ("label", "name"),
    [("Spool Pressure", "spool_pressure"), ("`spool_pressure`", "spool pressure")],
)
def test_identifier_and_spaced_heading_name_the_same_entry(label: str, name: str) -> None:
    page = (
        f"# Guide\n\n## {label}\n\nPressure defaults to seven bars.\n\n"
        "## Spool Pressure Monitor\n\nThe meter defaults to zero bars." + _OTHER
    )
    answer = select(page, f"What pressure does {name} use by default?", 30000)
    assert "seven bars" in answer.text and "zero bars" not in answer.text


def test_syntax_table_and_explanation_end_at_the_next_declaration() -> None:
    def directive(name: str, default: str, prose: str) -> str:
        return f"| Syntax: | `{name} value;` |\n| --- | --- |\n| Default: | {default} |\n\n{prose}"

    page = (
        "# Manual\n\n## Controls\n\n"
        + "\n\n".join(
            [
                directive("slow_feed", "eight", "An idle spindle advances on its return stroke."),
                directive(
                    "slow_feed_max", "twenty", "The spindle is checked on its outward stroke."
                ),
            ]
        )
        + _OTHER
    )
    text = select(
        page, "How does slow_feed advance an idle spindle and what is its default?", 30000
    ).text
    assert "eight" in text and "return stroke" in text and "twenty" not in text


def test_flag_declaration_beats_a_prompt_mentioning_its_longer_spelling() -> None:
    page = (
        "# Manual\n\n## Commands\n\n--warm \\<degree\\>\n\nA zero setting keeps the coil at rest."
        "\n\nBy default the winding stays cold."
        "\n\n--warm-all \\<degree\\>\n\nThe general warm-up uses --warm for every coil." + _OTHER
    )
    text = select(page, "What happens to the coil when --warm is set to zero?", 30000).text
    assert "--warm " in text and "keeps the coil at rest" in text and "general warm-up" not in text
    assert not setting_passage(blocks(page, 30000), "When is --warm-extra set to zero?", 30000)


def test_named_options_need_their_two_definitions_unless_one_explains_the_relation() -> None:
    refs = (
        "# Guide\n\n## Options\n\n- **feed_count** limits the number of passes to seven."
        "\n\n- **feed_time** limits each pass to five seconds." + _OTHER
    )
    both = select(refs, "What are the limits of feed_count and feed_time?", 30000).text
    assert "seven" in both and "five seconds" in both
    explanation = "If feed_time is also set, the timer wins when the two limits overlap."
    pair = refs.replace("\n\n- **feed_time**", f"\n\n  {explanation}\n\n- **feed_time**")
    both = select(pair, "If feed_count and feed_time overlap, which one wins?", 30000).text
    assert explanation in both and "five seconds" not in both


def test_incidental_option_reference_in_a_procedure_does_not_steal_its_question() -> None:
    page = (
        "# Tools\n\n## Colour repair\n\nTo repair a blue spool using --wash, "
        "replace the cracked pigment tube.\n\n## Options\n\n--wash\n\n"
        "Run a wash cycle over the blue housing." + _OTHER
    )
    text = select(page, "How do I repair a blue spool using --wash?", 30000).text
    assert "replace the cracked pigment tube" in text


def test_record_labels_and_api_method_signatures_keep_their_own_readers() -> None:
    records = "# Funds\n\n## ABC\n\n**ABC**\n\nFive shares.\n\n## XYZ\n\n**XYZ**\n\nSeven shares."
    assert not setting_passage(blocks(records, 30000), "ABC and XYZ shares", 30000)
    api = "# Library\n\n## spinCoil\n\nFloat spinCoil(int speed)\n\nReturns a number." + _OTHER
    assert not setting_passage(blocks(api, 30000), "spinCoil signature parameters", 30000)


def test_two_details_separated_within_a_single_flag_entry_keep_both() -> None:
    page = (
        "# Device\n\n## Switches\n\n--calibrate, -C\n\nThe calibration pressure is six bars."
        "\n\n"
        + "Keep the workbench free of oil. "
        * 28
        + "\n\nFreezing interrupts the cycle and clears the gauge."
        "\n\n--clean, -c\n\nCleaning also checks the calibration pressure." + _OTHER
    )
    text = select(
        page, "What pressure does -C require, and what happens after freezing?", 30000
    ).text
    assert "six bars" in text and "clears the gauge" in text
    assert "workbench" not in text and "Cleaning also" not in text


def test_exact_identifier_wins_when_spaced_spelling_defines_a_different_setting() -> None:
    page = (
        "# Reader\n\n## `page_weight`\n\nThe default weight is three pounds."
        "\n\n## Page Weight\n\nThe old shelf uses a default weight of nine pounds." + _OTHER
    )
    answer = select(page, "What is the default weight of page_weight?", 30000)
    assert "three pounds" in answer.text and "nine pounds" not in answer.text
