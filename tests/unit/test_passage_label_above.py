"""A value on the line under its label is shown with it, whatever the ranking chose."""

from hearth.answers.passages.label_above import values_under_labels
from hearth.output.render import render_document
from tests.support.fake_engine import page

FILLER = "\n\n".join(
    f"The lamp and its shade number {n} come from the workshop in the harbour district, where "
    "every shade of the lamp is cut, sewn and packed by hand before it leaves."
    for n in range(60)
)
PAGE = f"# Harbour lamp\n\n{FILLER}\n\n## Shade:\n\nNavy\n\n## Material:\n\nLinen\n\n{FILLER}"


def test_the_value_under_the_asked_label_reaches_the_reply() -> None:
    reply = render_document(page("https://example.com/lamp", text=PAGE), query="lamp shade")
    assert "Shade:\nNavy" in reply and "Linen" not in reply


def test_only_a_label_the_question_names_brings_its_value() -> None:
    text = "Example:\nrun it\n\nColor and size:\nNavy, L\n\nColor:\nNavy\n\nColor:\n## Reviews"
    assert values_under_labels(text, "example of the color", "") == ("Color:\nNavy",)
    assert not values_under_labels(text, "color", "Color:\n\nNavy")
    assert not values_under_labels("The color:\n\nof the sea", "the sea", "")


def test_a_long_question_names_a_label_with_an_ordinary_word() -> None:
    question = (
        "I am looking at the lamp from the harbour workshop on this page and would like to know "
        "which shade is selected for it at the moment, so what does the page say?"
    )
    assert values_under_labels("Shade:\n\nNavy\n\nThis:\n\nThat", question, "") == ("Shade:\nNavy",)
