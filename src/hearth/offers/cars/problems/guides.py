"""Two attributed, model-wide observations from public reliability pages."""

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.offers.cars.official.common import RecordSource, batch, claim, ref, row

_CC = "https://www.carcomplaints.com/"
_RP = "https://repairpal.com/reliability/"
_PART = r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*"


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def _cc(q: CarQuery) -> Iterable[str]:
    def slug(text: str) -> str:
        return "_".join(
            x if any(c.isdigit() for c in x) or (x.isupper() and len(x) <= 3) else x.capitalize()
            for x in text.split()
        )

    yield f"{_CC}{slug(q.make or '')}/{slug(q.model or '')}/"


def _rp(q: CarQuery) -> Iterable[str]:
    yield _RP + "/".join(_words(x or "").replace(" ", "-") for x in (q.make, q.model))


def _guide(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    cc = t.source == "carcomplaints"
    if t.url not in (_cc(q) if cc else _rp(q)):
        raise ValueError("wrong guide URL")
    name = f"{q.make} {q.model}"
    heading = name if cc else f"{name} Reliability Rating"
    if not any(
        _words(h) == _words(heading) for h in re.findall(r"^# ([^\n]+)$", doc.markdown, re.M)
    ):
        raise ValueError("wrong guide model")
    if cc:
        category = re.search(
            r"\*\*Worst Category\*\*\s+\[([A-Za-z][A-Za-z &/-]{0,50}) Problems\]"
            r"\(([^)\s]+)\)",
            doc.markdown,
            re.I,
        )
        if not category or not category[2].startswith(t.url):
            raise ValueError("no labelled category")
        note = f"ranks {category[1].lower()} worst across model years"
        where = "Model Year Comparison · Worst Category"
    else:
        score = re.search(
            r"The " + re.escape(name) + r" Reliability Rating is ([0-5](?:\.\d)?) "
            r"out of (5(?:\.0)?)\b",
            doc.markdown,
            re.I,
        )
        if not score or float(score[1]) > 5:
            raise ValueError("no model rating")
        note = f"model-wide reliability rating {score[1]}/{score[2]}"
        where = "Reliability Rating Breakdown"
    source = ref(t, doc, where)
    return batch(t, doc, (row(source, urlsplit(t.url).path, (claim(source, "guide", note),)),))


CARCOMPLAINTS = RecordSource(
    "carcomplaints",
    lambda u: bool(re.fullmatch(re.escape(_CC) + rf"{_PART}/{_PART}/", u)),
    _cc,
    _guide,
)
REPAIRPAL = RecordSource(
    "repairpal", lambda u: bool(re.fullmatch(re.escape(_RP) + rf"{_PART}/{_PART}", u)), _rp, _guide
)
