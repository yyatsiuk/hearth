"""When a page says it was published and last changed (docs/DESIGN.md section 5, Dates).

Only what the page states in a machine-readable way counts, never a date guessed from its
text. Each field takes the most trusted source that states it:

1. JSON-LD: the page's main item (an article, a posting or the web page itself).
2. Meta tags: Open Graph, Dublin Core, Highwire `citation_*` and a few publishers' own.
3. Microdata: `itemprop` dates of the page's item, and `<time pubdate>`.

Within one source, values that disagree are no value: a listing of articles states many
dates, none of them the page's. The HTTP `Last-Modified` header is reported on its own
(`http_last_modified`), when the page states no time of change and the header is at least a
day older than the read (servers that build pages on request send "now"); it is not the
page's update time, because a site rebuild sets it on every page.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit

from hearth.engine.extract.structured_data import ld_documents, ld_items, schema_types
from hearth.text.dates import When, parse_when, plausible

# schema.org types whose dates are the page's own. An article-like item beats the page.
_ARTICLES = frozenset(
    {
        "Article",
        "AdvertiserContentArticle",
        "AnalysisNewsArticle",
        "APIReference",
        "BackgroundNewsArticle",
        "BlogPosting",
        "DiscussionForumPosting",
        "LiveBlogPosting",
        "MedicalScholarlyArticle",
        "NewsArticle",
        "OpinionNewsArticle",
        "Question",
        "Report",
        "ReportageNewsArticle",
        "ReviewNewsArticle",
        "SatiricalArticle",
        "ScholarlyArticle",
        "SocialMediaPosting",
        "TechArticle",
    }
)
_PAGES = frozenset(
    {
        "WebPage",
        "AboutPage",
        "CollectionPage",
        "FAQPage",
        "ItemPage",
        "MedicalWebPage",
        "ProfilePage",
        "QAPage",
    }
)
# Meta tag names in order of preference for each field.
PUBLISHED_META = (
    "article:published_time",
    "og:article:published_time",  # Same article property with a redundant Open Graph prefix.
    "citation_publication_date",
    "dc.date.issued",
    "dcterms.created",
    "prism.publicationdate",  # Nature and other publishers (eval: paper-nature-deeplearning)
    "parsely-pub-date",
    "sailthru.date",
    "citation_online_date",
    "dc.date",
    "date",
)
MODIFIED_META = (
    "article:modified_time",
    "og:updated_time",
    "og:article:modified_time",  # martinfowler.com (eval: article-fowler-microservices)
    "dcterms.modified",
    "ms.date",  # The documentation publisher's last substantive edit to this page.
    "last-modified",
    "revised",
)
_HEAD_DATES = {"og:article:published_time", "og:article:modified_time", "ms.date"}
_WANTED_META = frozenset(PUBLISHED_META + MODIFIED_META)
_MICRODATA_PUBLISHED = (frozenset({"datePublished", "pubdate"}), frozenset({"dateCreated"}))
_MICRODATA_MODIFIED = (frozenset({"dateModified"}),)
# Servers that build a page on request send the time of the request as Last-Modified.
LAST_MODIFIED_AGE = timedelta(days=1)


class Element(Protocol):
    """A parsed DOM node: a snapshot `Node` or a static reader's `ContentNode`."""

    @property
    def tag(self) -> str: ...
    @property
    def attrs(self) -> Mapping[str, str]: ...
    @property
    def text(self) -> str: ...
    @property
    def children(self) -> Sequence[Element]: ...


@dataclass(frozen=True, slots=True)
class PageDates:
    published: When | None = None
    modified: When | None = None
    # The server's Last-Modified, kept apart from the page's own dates: on the eval pages it
    # was a site rebuild or deploy time far more often than an edit (docs/DESIGN.md 5, Dates).
    served: When | None = None
    published_from: str = ""  # which source stated it, for measurement
    modified_from: str = ""

    def meta(self) -> dict[str, str]:
        found = {
            "published_time": self.published,
            "modified_time": self.modified,
            "http_last_modified": self.served,
        }
        return {key: when.text for key, when in found.items() if when is not None}


@dataclass(slots=True)
class _Found:
    """What one pass over the DOM collects for the sources above."""

    ld_json: list[str] = field(default_factory=list)
    meta: list[tuple[str, str]] = field(default_factory=list)
    # (property, value); the property is "pubdate" for <time pubdate>.
    microdata: list[tuple[str, str]] = field(default_factory=list)


def _page_scope(itemtype: str) -> bool:
    return bool(schema_types(itemtype.split()) & (_ARTICLES | _PAGES))


def _text(node: Element) -> str:
    parts: list[str] = []
    pending: list[Element] = [node]
    while pending:
        item = pending.pop()
        parts.append(item.text)
        pending.extend(reversed(item.children))
    return "".join(parts)


def _collect(root: Element) -> _Found:
    found = _Found()
    # (node, nearest item scope: None outside any item, True when it is the page's item)
    pending: list[tuple[Element, bool | None, bool]] = [(root, None, False)]
    while pending:
        node, scope, head = pending.pop()
        head = head or node.tag == "head"
        attrs = node.attrs
        if node is not root and getattr(node, "frame_url", None):
            continue  # an embedded document (an ad, a tweet) states its own dates
        if node.tag == "script":
            if attrs.get("type", "").split(";")[0].strip().lower() == "application/ld+json":
                found.ld_json.append(_text(node))
            continue
        prop = attrs.get("itemprop", "")
        if prop in {"datePublished", "dateCreated", "dateModified"} and "itemscope" not in attrs:
            value = attrs.get("datetime") if node.tag == "time" else attrs.get("content")
            if value and scope is not False:
                found.microdata.append((prop, value))
        elif node.tag == "time" and "pubdate" in attrs and attrs.get("datetime"):
            found.microdata.append(("pubdate", attrs["datetime"]))
        if node.tag == "meta":  # docs.docker.com marks one tag both ways
            key = attrs.get("property") or attrs.get("name") or attrs.get("http-equiv") or ""
            if (
                key.lower() in _WANTED_META
                and (head or key.lower() not in _HEAD_DATES)
                and attrs.get("content")
            ):
                found.meta.append((key.lower(), attrs["content"]))
        if "itemscope" in attrs:
            scope = _page_scope(attrs.get("itemtype", ""))
        pending.extend((child, scope, head) for child in reversed(node.children))
    return found


def _same_page(url: str) -> str:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    if not parts.netloc:
        return ""
    # http and https, a trailing slash and a fragment do not make another page.
    return f"{parts.netloc.lower()}{parts.path.rstrip('/')}" + (
        f"?{parts.query}" if parts.query else ""
    )


def _identifiers(item: Mapping[str, Any]) -> set[str]:
    found = set()
    for key in ("url", "@id", "mainEntityOfPage"):
        value = item.get(key)
        if isinstance(value, dict):
            value = value.get("@id") or value.get("url")
        if isinstance(value, str) and (same := _same_page(value)):
            found.add(same)
    return found


def _agreed(values: Sequence[When]) -> When | None:
    """The first value when every value can mean the same moment, else None."""
    if all(value.overlaps(values[0]) for value in values[1:]):
        return values[0]
    return None


def _plausible(raw: object, read_at: datetime) -> When | None:
    if isinstance(raw, dict):
        raw = raw.get("@value")
    if not isinstance(raw, str):
        return None
    when = parse_when(raw)
    return when if when is not None and plausible(when, read_at) else None


def _ld_field(
    groups: Sequence[Sequence[Mapping[str, Any]]], keys: Sequence[str], read_at: datetime
) -> tuple[bool, When | None]:
    """(stated, value): the first group and key that state the field decide it."""
    for key in keys:
        for group in groups:
            values = [w for item in group if (w := _plausible(item.get(key), read_at))]
            if values:
                return True, _agreed(values)
    return False, None


def _own_course(item: Mapping[str, Any], page: frozenset[str], documents: list[object]) -> bool:
    # A course is itself published content when it names this page or is its sole root item.
    # A course in a catalog (like a product in a review) dates a separate work.
    types = schema_types(item.get("@type"))
    if "Course" not in types or types & {"Product", "SoftwareApplication"}:
        return False
    root = len(documents) == 1 and documents[0] is item
    owners = [key for key in ("url", "mainEntityOfPage") if key in item]
    url = item.get("url")
    if not root and "mainEntityOfPage" not in item and isinstance(url, str) and "#" in url:
        return False  # A catalog's fragment URL can identify a course within the listing.
    if not root and not owners:
        return False  # A fragment inside a catalog can name a course card.
    for key in ("url", "mainEntityOfPage", "@id"):
        if key not in item:
            continue
        if not _identifiers({key: item[key]}) & page:
            return False
    return True


def _from_ld(
    texts: Sequence[str], page: frozenset[str], read_at: datetime
) -> tuple[When | None, When | None]:
    documents = list(ld_documents(texts))
    items = [
        item
        for document in documents
        for item in ld_items(document)
        if schema_types(item.get("@type")) & (_ARTICLES | _PAGES)
        or _own_course(item, page, documents)
    ]
    # An item that names this page is the page's item; others may be related stories.
    pool = [item for item in items if _identifiers(item) & page] or items
    groups = (
        [item for item in pool if schema_types(item.get("@type")) & _ARTICLES],
        [item for item in pool if not schema_types(item.get("@type")) & _ARTICLES],
    )
    stated, published = _ld_field(groups, ("datePublished",), read_at)
    if not stated:
        created = [
            [item for item in group if "Course" not in schema_types(item.get("@type"))]
            for group in groups
        ]
        published = _ld_field(created, ("dateCreated",), read_at)[1]
    return published, _ld_field(groups, ("dateModified",), read_at)[1]


def _from_meta(
    tags: Sequence[tuple[str, str]], names: Sequence[str], read_at: datetime
) -> tuple[When | None, str]:
    for name in names:
        values = [w for key, value in tags if key == name if (w := _plausible(value, read_at))]
        if values:
            if name in _HEAD_DATES and len({w.day for w in values}) > 1:
                return None, ""  # Conflicting calendar dates cannot identify one edition.
            return values[0], f"meta {name}"
    return None, ""


def _from_microdata(
    values: Sequence[tuple[str, str]], fallbacks: Sequence[frozenset[str]], read_at: datetime
) -> When | None:
    """The first set of properties the page states decides, as for JSON-LD."""
    for props in fallbacks:
        found = [w for prop, value in values if prop in props if (w := _plausible(value, read_at))]
        if found:
            return _agreed(found)
    return None


def _last_modified(headers: Mapping[str, str], read_at: datetime) -> When | None:
    when = _plausible(headers.get("last-modified", ""), read_at)
    if when is None or when.latest > read_at - LAST_MODIFIED_AGE:
        return None
    return when


def _first(*candidates: tuple[When | None, str]) -> tuple[When | None, str]:
    return next(((when, source) for when, source in candidates if when), (None, ""))


def page_dates(
    root: Element,
    headers: Mapping[str, str],
    read_at: datetime,
    page_urls: Iterable[str] = (),
) -> PageDates:
    """The page's own publication and last-change dates, from the most trusted source."""
    if read_at.tzinfo is None:
        read_at = read_at.replace(tzinfo=UTC)
    found = _collect(root)
    page = frozenset(same for url in page_urls if (same := _same_page(url)))
    ld_published, ld_modified = _from_ld(found.ld_json, page, read_at)
    md = found.microdata
    published, published_from = _first(
        (ld_published, "json-ld"),
        _from_meta(found.meta, PUBLISHED_META, read_at),
        (_from_microdata(md, _MICRODATA_PUBLISHED, read_at), "microdata"),
    )
    modified, modified_from = _first(
        (ld_modified, "json-ld"),
        _from_meta(found.meta, MODIFIED_META, read_at),
        (_from_microdata(md, _MICRODATA_MODIFIED, read_at), "microdata"),
    )
    if published and modified and modified.latest < published.earliest:
        modified, modified_from = None, ""  # a change before the publication is an error
    served = None if modified else _last_modified(headers, read_at)
    if published and served and served.latest < published.earliest:
        served = None
    return PageDates(published, modified, served, published_from, modified_from)
