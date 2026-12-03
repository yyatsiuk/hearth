"""A business or place page's own facts, written ahead of its ordinary reading.

Local pages put the facts a visitor asks for (address, phone, the week's hours, holiday
hours, rating) into schema.org data, while the visible page draws them in widgets that a
question's passage selection skipped: the San Jose library's weekly hours and phone came
back only on a second, full read (2026-11-26). The facts are the page's own data, shown
as stated: nothing is computed, and a rating is never derived from reviews. A block is
shown only for a place with a real name and an address or a phone; on a page about one
place, what its own text says about closures, hours and phone joins the block, labelled
as the page's text.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from hearth.engine.extract.place import fields as field
from hearth.engine.extract.place.closures import special_statements
from hearth.engine.extract.place.fields import Data
from hearth.engine.extract.place.hours import regular_hours, special_hours
from hearth.engine.extract.place.micro import place_item
from hearth.engine.extract.place.text import (
    Line,
    link_phone,
    page_lines,
    per_site_ratings,
    stated_status,
    written_hours,
)
from hearth.engine.extract.place.types import PLACE_TYPES
from hearth.engine.extract.product.data import Item, elements, objects, scalar
from hearth.engine.extract.product.reading import literal
from hearth.engine.extract.structured_data import ld_documents, ld_items, schema_types
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import PageSnapshot

# A page that calls itself an article is about its story, not about the business that
# published it (a plumber's blog post carries the plumber's LocalBusiness).
_EDITORIAL = frozenset(
    {
        "Article",
        "NewsArticle",
        "BlogPosting",
        "LiveBlogPosting",
        "Report",
        "ScholarlyArticle",
        "TechArticle",
        "OpinionNewsArticle",
        "AnalysisNewsArticle",
        "ReviewNewsArticle",
    }
)
_MAX_PLACES = 5
_MAX_DEPARTMENTS = 6
_TEXT_MARKERS = ("as the page writes them", "from the page's link", "as the page says")


@dataclass(frozen=True, slots=True)
class PlaceReading:
    prefix: str
    source: str


@dataclass(frozen=True, slots=True)
class _Page:
    """What the page's own text says, read once for the whole page."""

    lines: tuple[Line, ...]
    per_site: bool
    single: bool  # the page is about one place, so its text speaks for that place
    snapshot: PageSnapshot


def _data(snapshot: PageSnapshot) -> Data:
    nodes = tuple(elements(snapshot.root))
    scripts = [
        text_content(n)
        for n in nodes
        if n.tag == "script"
        and n.attrs.get("type", "").lower().split(";")[0] == "application/ld+json"
    ]
    items = [item for document in ld_documents(scripts) for item in ld_items(document)]
    scopes = [n for n in nodes if "itemscope" in n.attrs and not n.attrs.get("itemprop")]
    scoped = [schema_types(n.attrs.get("itemtype", "").split()) for n in scopes]
    types = {t for item in items for t in schema_types(item.get("@type"))}.union(*scoped)
    graph = {key: i for i in items if isinstance(key := i.get("@id"), str) and len(i) > 1}
    places = [("JSON-LD", i) for i in items if schema_types(i.get("@type")) & PLACE_TYPES]
    places += [
        ("microdata", place_item(n))
        for n, kinds in zip(scopes, scoped, strict=True)
        if kinds & PLACE_TYPES
    ]
    return Data(tuple(places), graph, bool(types & _EDITORIAL))


def _department(part: Item, data: Data) -> str:
    name = scalar(part.get("name"))  # "Pharmacy" names a department well enough
    hours = regular_hours(part, data.resolve)
    stated = [text if label != "Hours as written" else f'"{text}"' for label, text in hours]
    facts = [f for f in (field.phone(part, data), *stated) if f]
    return f"- **{literal(name)}** {literal(' · '.join(facts))}" if name and facts else ""


def _departments(item: Item, data: Data) -> list[str]:
    lines = [
        line
        for e in objects(item.get("department"))
        if (line := _department(data.resolve(e), data))
    ]
    more = len(lines) - _MAX_DEPARTMENTS
    return lines[:_MAX_DEPARTMENTS] + ([f"- {more} more departments."] if more > 0 else [])


def _closures(item: Item, data: Data, page: _Page) -> list[str]:
    """Status and dated hours first: the data's, then what the page's text states."""
    lines = []
    if page.single and (status := stated_status(page.lines)):
        lines.append(f"- **Status, as the page says** {literal(status)}")
    if special := special_hours(item, data.resolve):
        lines.append(f"- **Special hours** {literal(special)}")
    said, more = special_statements(page.lines) if page.single else ([], 0)
    if said:
        lines.append("- **Special hours, as the page writes them**")
        lines.extend(f"  - {literal(text)}" for text in said)
        if more:
            lines.append(f"  - {more} more dated lines on the page.")
    return lines


def _contact_and_hours(item: Item, data: Data, page: _Page) -> list[str]:
    lines = []
    if where := field.address(item, data):
        lines.append(f"- **Address** {literal(where)}")
    if number := field.phone(item, data):
        lines.append(f"- **Phone** {literal(number)}")
    elif page.single and (linked := link_phone(page.snapshot)):
        lines.append(f"- **Phone, from the page's link** {literal(linked)}")
    hours = regular_hours(item, data.resolve)
    lines.extend(f"- **{label}** {literal(text)}" for label, text in hours)
    if not hours and page.single and (written := written_hours(page.lines)):
        lines.append(f"- **Hours, as the page's text writes them** {literal(written)}")
    return lines


def _block(item: Item, data: Data, page: _Page, read_on: str) -> list[str]:
    head = f"**Place** {literal(field.real_name(item))} ({field.kind(item)})"
    timed = [*_closures(item, data, page), *_contact_and_hours(item, data, page)]
    labels = (line.split("**")[1] for line in timed if line.startswith("- **"))
    if read_on and any("hours" in label.casefold() for label in labels):
        timed.append(f"- **Read by hearth on** {read_on}")
    rest = [
        ("Rating", field.rating(item, data, per_site_text=page.per_site)),
        ("Ratings by source", field.ratings_by_source(item, data)),
        ("Price range", scalar(item.get("priceRange"))),
        ("Coordinates", field.geo(item, data)),
    ]
    tail = [f"- **{k}** {literal(v)}" for k, v in rest if v]
    return [head, *timed, *tail, *_departments(item, data)]


def _read_on(snapshot: PageSnapshot) -> str:
    # The capture's own time, a field of the page value: the reader never reads the clock.
    captured = snapshot.captured_at
    moment: datetime = captured.astimezone(UTC) if captured.tzinfo else captured
    return moment.strftime("%A, %Y-%m-%d") + " (UTC)"


def _places(data: Data) -> list[tuple[str, Item]]:
    """Places with a real name and an address or a phone, each once."""
    seen: set[tuple[str, str]] = set()
    chosen = []
    for source, item in data.places:
        name, where = field.real_name(item), field.address(item, data)
        if not name or not (where or field.phone(item, data)):
            continue  # a type word or a bare name says nothing a visitor can use
        key = (name.casefold(), where)
        if key not in seen:
            seen.add(key)
            chosen.append((source, item))
    return chosen


def place_reading(snapshot: PageSnapshot) -> PlaceReading | None:
    data = _data(snapshot)
    if data.editorial or not data.places:
        return None
    places = _places(data)
    if not places:
        return None
    lines = page_lines(snapshot)
    page = _Page(lines, per_site_ratings(lines), len(places) == 1, snapshot)
    read_on = _read_on(snapshot)
    blocks: list[str] = []
    for _, item in places[:_MAX_PLACES]:
        block = _block(item, data, page, read_on)
        if any(line.startswith("- **Read by hearth on**") for line in block):
            read_on = ""  # said once, under the first hours shown
        blocks.append("\n".join(block))
    if len(places) > _MAX_PLACES:
        blocks.append(f"*{len(places)} places on this page; the first {_MAX_PLACES} are shown.*")
    source = " and ".join(dict.fromkeys(s for s, _ in places))
    quoted = any(marker in b for b in blocks for marker in _TEXT_MARKERS)
    marked = " and, where marked, its text" if quoted else ""
    closing = f"*Place facts from this page's own structured data ({source}){marked}.*"
    return PlaceReading("\n\n".join(blocks) + "\n\n" + closing, source)
