"""A ranked example travels with its configuration and its explanation."""

from hearth.answers.passages.select import select

_CHAPTER = """## Calibration

The flywheel regulator vibrates when the drive starts.

### Installation

The brass carrier needs two felt pads.

```ini
clearance = 17
```

Gently tighten the collar before restarting.
"""

_TAIL = "\n\n".join(
    f"Inspection point {n} is on the maintenance schedule for the shared workshop."
    for n in range(50)
)


def test_best_section_keeps_example_and_child_heading_then_ranks_other_passages() -> None:
    page = (
        "# Workshop\n\n"
        + _CHAPTER
        + "\n## Servicing\n\nThe regulator needs monthly oiling.\n\n## Schedule\n\n"
        + _TAIL
    )
    answer = select(page, "flywheel regulator vibrates", 490)
    assert "clearance = 17" in answer.text and "### Installation" in answer.text
    assert "Gently tighten the collar" in answer.text and "monthly oiling" in answer.text
    assert len(answer.text) <= 490


def test_oversized_example_does_not_displace_its_best_matching_passage() -> None:
    page = "# Workshop\n\n" + _CHAPTER + "\n\n" + _TAIL + "\n\n## Notes\n\nAnother task."
    answer = select(page, "flywheel regulator vibrates", 160)
    assert "The flywheel regulator vibrates" in answer.text
    assert len(answer.text) <= 160
