"""Only an exact current minor and its own published end date can enter the reply."""

import pytest

from hearth.changes.support import schedule_end


@pytest.mark.parametrize(
    ("schedule", "expected"),
    [
        (
            'schedules: [{release: "1.20", endOfLifeDate: "2028-02-29"},'
            ' {release: "1.2", endOfLifeDate: "2027-02-28"}]',
            "2027-02-28",
        ),
        ('schedules: [{release: "1.20", endOfLifeDate: "2028-02-29"}]', None),
        ('schedules: [{release: "1.2", maintenanceModeStartDate: "2027-02-28"}]', None),
        ('schedules: [{release: "1.2", endOfLifeDate: "2027-02-29"}]', None),
        ("not: [yaml", None),
    ],
)
def test_published_end_date(schedule: str, expected: str | None) -> None:
    day = schedule_end(schedule, "1.2")
    assert (day.isoformat() if day else None) == expected
