"""A question naming an example needs its explanation and a sample of any numeric trace."""

from hearth.passages import select


def _page() -> str:
    rows = "\n\n".join(f"{i} {i * 32} {i * 41}" for i in range(1, 17))
    return (
        "# Measurements\n\n## Cold calibration\n\nInput readings:\n\nStart with a cold probe.\n\n"
        f"{rows}\n\nRepeat the measurement after settling.\n\n"
        "## Hot calibration\n\nInput readings:\n\nUse the warm probe."
    )


def test_named_example_samples_a_numeric_trace_and_keeps_the_explanation() -> None:
    result = select(_page(), "Cold calibration", 3000).text
    assert "Start with a cold probe." in result
    assert "1 32 41" in result
    assert "16 512 656" not in result
    assert "Repeat the measurement after settling." in result


def test_numeric_value_in_the_question_keeps_the_named_record_value() -> None:
    result = select(_page(), "Cold calibration 656", 3000).text
    assert "16 512 656" in result
