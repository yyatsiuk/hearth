"""Prepare a rendered page and its extraction verdict before assembling the document."""

from dataclasses import dataclass

from hearth.engine.detect.verdict import Verdict
from hearth.engine.extract.distiller import DistillResult
from hearth.engine.extract.page_completeness import INCOMPLETE, missing_content
from hearth.engine.extract.place.own import WARNING as OWN_PLACE
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.engine.table.coverage import drawing_warnings
from hearth.output.warning_text import UNFILLED_VALUES
from hearth.output.withheld_content import access_warnings


@dataclass(frozen=True, slots=True)
class SnapshotReading:
    snapshot: PageSnapshot
    nodes: tuple[Node, ...]
    visible: str
    result: DistillResult
    readable: str
    words: int
    prompt: str | None
    withheld: int
    verdict: Verdict
    # Where text the page did not show was read from (hidden_text.py); empty for an ordinary read.
    hidden_source: str = ""


def reading_warnings(
    page: SnapshotReading,
    markdown: str,
    unfilled: bool,
    image_warning: str | None,
) -> tuple[str, ...]:
    snapshot, verdict = page.snapshot, page.verdict
    missing = missing_content(snapshot.root, page.readable) if verdict.status == "ok" else None
    return tuple(
        dict.fromkeys(
            (drawing_warnings(snapshot.root, snapshot.final_url) if verdict.status == "ok" else ())
            + ((INCOMPLETE + missing,) if missing else ())
            + ((image_warning,) if image_warning else ())
            + ((UNFILLED_VALUES,) if verdict.status == "ok" and unfilled else ())
            + tuple(INCOMPLETE + warning for warning in snapshot.number_warnings)
            + page.result.warnings
            + verdict.warnings
            + (access_warnings(markdown) if verdict.status == "ok" else ())
            + (("thin_content",) if verdict.status == "ok" and page.words < 50 else ())
            + ((f"{OWN_PLACE}:{page.withheld}",) if page.withheld else ())
        )
    )
