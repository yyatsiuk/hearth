"""Configuration-scoped NHTSA stars and IIHS crashworthiness grades."""

import re
from urllib.parse import unquote

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.offers.cars.official.common import RecordSource, batch, claim, matches_model, ref, row

VEHICLE_SEGMENT = r"[A-Za-z0-9]+(?:(?:-|%20)[A-Za-z0-9]+)*"
VEHICLE = re.compile(
    rf"https://www\.nhtsa\.gov/vehicle/((?:19|20)\d\d)/({VEHICLE_SEGMENT})/({VEHICLE_SEGMENT})/"
    rf"({VEHICLE_SEGMENT})/(AWD|FWD|RWD|4WD|2WD)",
    re.ASCII,
)
IIHS_PAGE = re.compile(
    r"https://www\.iihs\.org/ratings/vehicle/([a-z0-9]+(?:-[a-z0-9]+)*)/"
    r"([a-z0-9]+(?:-[a-z0-9]+)*)/((?:19|20)\d\d)",
    re.ASCII,
)


def _plain(text: str) -> str:
    text = re.sub(r"\[Image:[^\]\n]*\]", "", text, flags=re.I)
    text = re.sub(r"\[([^\]\n]+)\]\([^()\s]+\)", r"\1", text)
    return text.replace("\\|", " ").replace("**", "").replace("\\-", "-")


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def _identity(doc: Document, expected: str) -> bool:
    # Tie the resolved URL to the page title or main heading, not another tested vehicle.
    headings = re.findall(r"^# ([^\n]+)", doc.markdown, re.M) or [doc.title or ""]
    return len(headings) == 1 and any(
        " " + _words(expected) + " " in " " + _words(h) + " " for h in headings
    )


def vehicle_page(
    q: CarQuery, t: ReadTarget, doc: Document, *, configuration: tuple[str, ...] | None = None
) -> Batch:
    if configuration is None:
        m = VEHICLE.fullmatch(t.url)
        assert m
        configuration = tuple(unquote(v) for v in m.groups())
    year, make, model, body, drive = configuration
    scope = " ".join((year, make, model, body, drive))
    # The rendered H1 sometimes glues the body to the model. The document title is spaced.
    if not matches_model(q, year, make, model) or not (
        _identity(doc, scope) or _identity(doc, scope.replace(f"{model} {body}", model + body))
    ):
        raise ValueError("Configuration mismatch")
    if q.trim and _words(q.trim) not in {_words(body), _words(drive), _words(body + " " + drive)}:
        raise ValueError("Requested configuration differs from the NHTSA record")
    text = _plain(doc.markdown)
    r = ref(t, doc, "vehicle header · " + scope)
    claims = []
    if q.effective_topic == "investigations":
        if count := re.search(r"(?im)^\s*Investigations\s*[:|]?\s*(\d+)\s*$", text):
            claims.append(claim(r, "investigations_count", int(count[1]), "count", "model page"))
        reason = (
            "The model page supplies a count. Individual actions come from the dated publisher ZIP."
        )
    elif q.effective_topic == "safety":
        for name, heading in (
            ("overall_stars", r"Overall Safety Rating"),
            ("rollover_stars", r"Rollover(?: Resistance(?: Star Rating)?)?"),
        ):
            pat = rf"(?im)^\s*(?:{heading}\s*[:|]?\s*([1-5])/5|([1-5])/5[ \t]+{heading})\s*$"
            found = {int(a or b) for a, b in re.findall(pat, text)}
            if len(found) == 1:
                score = found.pop()
                claims.append(
                    claim(
                        ref(t, doc, f"{scope} · {name.replace('_stars', '')} rating"),
                        name,
                        score,
                        "stars",
                        scope,
                    )
                )
        if claims:
            claims.append(claim(r, "scale_max", 5, "stars", "NHTSA"))
        reason = ""
    else:
        raise ValueError("Wrong topic")
    if not claims:
        raise ValueError("No configuration-specific facts")
    claims.extend(
        (
            claim(r, "year", int(year)),
            claim(r, "make", make),
            claim(r, "model", model),
            claim(r, "body", body),
            claim(r, "drivetrain", drive),
        )
    )
    return batch(t, doc, [row(r, t.url, claims)], reason=reason)


def _iihs_identity(doc: Document, year: str, make: str, model: str, slug: str) -> bool:
    expected = {_words(f"{year} {make} {model}"), _words(f"{year} {make} {slug}")}
    headings = re.findall(r"^# ([^\n]+)", doc.markdown, re.M)
    # A title may end in the publisher's name. An extra model suffix changes the subject.
    titles = (re.split(r"\s+[|\u2013]\s+", doc.title or "")[0], *headings)
    return any(_words(title) in expected for title in titles)


def _iihs(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    m = IIHS_PAGE.fullmatch(t.url)
    assert m
    make, slug, year = m.groups()
    # The body suffix on these vehicle pages is separate from the model name.
    model = re.sub(r"-\d-door-(?:suv|car|sedan|hatchback|wagon|pickup|van|coupe)$", "", slug)
    make_words = make.replace("-", " ")
    model_words = model.replace("-", " ")
    if (
        q.effective_topic != "safety"
        or (q.make and _words(q.make) != make_words)
        or (q.model and _words(q.model) != model_words)
        or (q.years and q.years != (int(year), int(year)))
        or (q.trim and f" {_words(q.trim)} " not in f" {_words(slug)} ")
        or not _iihs_identity(doc, year, make_words, model_words, slug)
    ):
        raise ValueError("Wrong IIHS model year")
    text = _plain(doc.markdown)
    test = re.search(
        r"(?im)^\s*\|\s*Small overlap front:\s*driver-side\s*\|\s*([GAMP])\s*\|\s*$", text
    )
    if not test:
        raise ValueError("Missing driver-side grade")
    r = ref(t, doc, "Crashworthiness · Small overlap front: driver-side")
    claims = [
        claim(r, "driver_small_overlap", test[1], qualifier="IIHS driver-side small overlap"),
        claim(r, "year", int(year)),
        claim(r, "make", q.make or make),
        claim(r, "model", q.model or model),
    ]
    condition = re.search(r"(?im)^\s*Award applies only to vehicles with ([^\n]+)", text)
    if condition:
        ar = ref(t, doc, "award applicability")
        for phrase in re.split(r"\s+and\s+", condition[1].strip().strip(".")):
            if re.fullmatch(r"[a-zA-Z][a-zA-Z -]{1,65}", phrase):
                claims.append(claim(ar, "award_conditions", phrase))
    return batch(t, doc, [row(r, t.url, claims)])


IIHS = RecordSource("iihs", lambda u: bool(IIHS_PAGE.fullmatch(u)), lambda _: (), _iihs)
