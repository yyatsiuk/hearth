"""A numbered item that runs over several paragraphs keeps its number when asked for by it."""

from hearth.answers.passages.select import selection

_START_1 = "1\\. An ear hole opening earphone device, comprising:"
_SENSOR = (
    "a sensor unit configured to detect an overlap between a headphone device and the earphone "
    "device in a frequency range; and"
)
_ASKED = "claim 1 headphone overlap frequency range"


def _filler(count: int = 40) -> str:
    return "\n\n".join(
        f"Background paragraph {n} about unrelated gadgets, batteries and cables. " * 3
        for n in range(count)
    )


def _claims(first: str = _START_1) -> str:
    return (
        "### Claims (3)\n\n"
        f"{first}\n\n"
        "a microphone configured to collect first audio;\n\n"
        f"{_SENSOR}\n\n"
        "a wireless communication unit configured to transmit the generated audio signal.\n\n"
        "2\\. The ear hole opening earphone device according to claim 1, wherein the sensor "
        "is ultrasonic.\n\n"
        "3\\. The ear hole opening earphone device according to claim 2, wherein the "
        "noise range is higher.\n"
    )


def _page(claims: str | None = None) -> str:
    return f"### Description\n\n{_filler()}\n\n{claims or _claims()}"


def test_a_requested_claim_keeps_its_number_above_the_paragraph_that_matched() -> None:
    text = selection(_page(), _ASKED, 1500).excerpt.text
    assert _START_1 in text and _SENSOR in text
    assert text.index(_START_1) < text.index(_SENSOR)  # source order
    assert text.count("### Claims (3)") == 1


def test_the_number_stays_when_a_larger_room_is_filled_by_other_matches() -> None:
    # Dependent claims repeat "according to claim 1", so the room fills with weaker matches.
    claims = _claims() + "".join(
        f"{n}\\. The device according to claim 1, wherein the headphone overlap range is {n}.\n\n"
        for n in range(4, 30)
    )
    text = selection(_page(claims), _ASKED, 2500).excerpt.text
    assert len(text) <= 2500
    assert _START_1 in text and _SENSOR in text


def test_a_number_the_question_does_not_ask_for_is_not_borrowed() -> None:
    text = selection(_page(), "headphone overlap frequency range", 1500).excerpt.text
    assert _SENSOR in text and _START_1 not in text


def test_a_paragraph_of_another_claim_does_not_borrow_the_requested_claims_number() -> None:
    claims = (
        "### Claims (3)\n\n"
        "1\\. A power supply, comprising a cable.\n\n"
        "2\\. An ear hole opening earphone device, comprising:\n\n"
        "a microphone configured to collect first audio;\n\n"
        f"{_SENSOR}\n\n"
        "3\\. A method of charging a case.\n"
    )
    text = selection(_page(claims), _ASKED, 1500).excerpt.text
    assert _SENSOR in text
    assert "1\\. A power supply" not in text and "2\\. An ear hole" not in text


def test_a_list_under_another_heading_with_the_same_number_is_not_borrowed() -> None:
    claims = (
        _claims(first="1\\. A casing for a battery.").replace(_SENSOR, "an unrelated line;")
        + "\n### Method steps\n\n"
        "1\\. Mount the unit on the stand.\n\n"
        f"{_SENSOR}\n\n"
        "2\\. Tighten the screw by hand.\n"
    )
    text = selection(_page(claims), _ASKED, 1500).excerpt.text
    assert _SENSOR in text
    assert "1\\. Mount the unit" not in text


def test_a_first_paragraph_too_large_for_the_room_is_not_forced_in() -> None:
    long_start = "1\\. An ear hole opening earphone device, " + "comprising a part, " * 80
    text = selection(_page(_claims(first=long_start)), _ASKED, 1500).excerpt.text
    assert len(text) <= 1500
    assert _SENSOR in text and long_start not in text


def test_a_claim_two_paragraphs_up_is_kept_with_a_gap_marker_between() -> None:
    claims = _claims().replace(
        "a microphone configured to collect first audio;\n\n",
        "a microphone configured to collect first audio;\n\n" + "filler words " * 60 + "\n\n",
    )
    text = selection(_page(claims), _ASKED, 1500).excerpt.text
    assert text.index(_START_1) < text.index(_SENSOR)
    assert "words skipped" in text[text.index(_START_1) : text.index(_SENSOR)]


def test_the_number_does_not_displace_a_passage_that_answers_another_part_of_the_question() -> None:
    battery = (
        "The battery capacity of the housing is 120 mAh and the battery lasts eight hours "
        "of playback time."
    )
    page = f"### Description\n\n{_filler(20)}\n\n{battery}\n\n{_filler(20)}\n\n{_claims()}"
    asked = "claim 1 headphone overlap frequency range battery capacity"
    for room in (380, 400):
        text = selection(page, asked, room).excerpt.text
        assert battery in text and _SENSOR in text, room
