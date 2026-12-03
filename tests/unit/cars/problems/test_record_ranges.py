"""A model-record topic over a year range answers with the problem-years table's columns."""

from hearth.daemon.offer_car_plan import plan
from hearth.offers.cars.problems import render_problems
from hearth.offers.cars.problems.models import ProblemReport, Year


def _year(year: int, complaints: int, overview: int | None) -> Year:
    return Year(
        year=year,
        complaints=complaints,
        complaint_source=None,
        recall_source=None,
        lookup_model="FOCUS",
        overview_complaints=overview,
        overview_recalls=None,
        complaint_conflict=overview is not None and overview != complaints,
        recall_conflict=False,
        records=complaints,
        top=(),
        crashes=1,
        fires=0,
        injuries=2,
        deaths=0,
        recalls=4,
        do_not_drive=0,
        park_outside=0,
        urgent=0,
        campaigns=(),
        investigation_source=None,
        investigations=1,
        communications=9,
        coverage=(),
    )


_REPORT = ProblemReport(
    make="Ford",
    model="Focus",
    focus=None,
    years=(_year(2012, 3772, 3805), _year(2013, 2000, None)),
    median=None,
    fewest=(2013,),
    findings=(),
    notes=(),
    coverage=(),
)


def test_a_record_topic_over_a_range_routes_to_the_problem_years_table() -> None:
    for topic in ("complaints", "recalls", "investigations"):
        arguments = {
            "kind": "car_model",
            "make": "Ford",
            "model": "Focus",
            "years": [2009, 2018],
            "topic": topic,
        }
        (part,) = plan(arguments)
        assert (part.query.topic, part.view) == ("problems", topic)
    (single,) = plan({**arguments, "years": [2012, 2012], "topic": "complaints"})
    assert (single.query.topic, single.view) == ("complaints", None)


def test_the_complaints_view_keeps_only_its_columns_and_names_both_counts() -> None:
    text = render_problems(_REPORT, view="complaints")
    assert "|Year|Complaints (crash/fire/injured/dead)|Top component (reports)|\n" in text
    assert "Recalls" not in text and "Investigations" not in text
    assert "|2012|3772 (1/0/2/0) (3805 on NHTSA overview)|—|" in text
    assert "the second is NHTSA's overview total" in text
    recalls = render_problems(_REPORT, view="recalls")
    assert "|Year|Recalls (urgent)|\n" in recalls and "|2013|4 (0)|" in recalls
    assert "Complaints" not in recalls
    assert "the second is NHTSA's overview total" in render_problems(_REPORT)
