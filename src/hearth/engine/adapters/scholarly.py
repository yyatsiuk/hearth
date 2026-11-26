"""OpenAlex index records and arXiv submission listings from bounded API responses."""

from defusedxml.ElementTree import fromstring
from pydantic import BaseModel, Field

from hearth.engine.adapters.arxiv import _ATOM, _text, paper
from hearth.engine.adapters.official_data import obj
from hearth.engine.adapters.official_text import Summary
from hearth.engine.adapters.official_urls import Record


class _Named(BaseModel):
    id: str | None = None
    display_name: str | None = None


class _Authorship(BaseModel):
    author: _Named


class _Location(BaseModel):
    source: _Named | None = None


class _Work(BaseModel):
    id: str = Field(pattern=r"^https://openalex\.org/W\d+$")
    title: str
    doi: str | None = None
    type: str | None = None
    publication_date: str | None = None
    cited_by_count: int = Field(ge=0)
    authorships: tuple[_Authorship, ...] = ()
    primary_location: _Location | None = None
    updated_date: str | None = None

    def line(self) -> str:
        names = ", ".join(
            a.author.display_name for a in self.authorships[:3] if a.author.display_name
        )
        if len(self.authorships) > 3:
            names += " et al."
        venue = self.primary_location.source if self.primary_location else None
        return " · ".join(
            filter(
                None,
                (
                    f"[{self.title}]({self.id})",
                    f"{self.cited_by_count} citations",
                    self.publication_date,
                    names,
                    venue.display_name if venue else None,
                    self.doi,
                    self.type,
                ),
            )
        )


class _Metrics(BaseModel):
    h_index: int | None = Field(default=None, ge=0)


class _Author(BaseModel):
    id: str = Field(pattern=r"^https://openalex\.org/A\d+$")
    display_name: str
    orcid: str | None = None
    works_count: int | None = Field(default=None, ge=0)
    cited_by_count: int | None = Field(default=None, ge=0)
    summary_stats: _Metrics
    last_known_institutions: tuple[_Named, ...] | None = None
    updated_date: str | None = None


def _identity(record: Record, url: str, doi: str | None = None) -> None:
    key = record.key.casefold()
    if key.startswith("doi:"):
        matches = (doi or "").removeprefix("https://doi.org/").casefold() == key[4:]
    else:
        matches = url.rsplit("/", 1)[-1].casefold() == key
    if not matches:
        raise ValueError("The index returned a different record")


def _work_lines(items: list[_Work]) -> tuple[str, ...]:
    lines: list[str] = []
    previous: dict[tuple[str, str], tuple[int, str | None]] = {}
    for item in items:
        # A namesake or a title alone cannot identify another version. Never add counts.
        first = item.authorships[0].author.id if item.authorships else None
        key = (" ".join(item.title.casefold().split()), first or "")
        other = previous.get(key) if first else None
        if other and (other[1] == "preprint") != (item.type == "preprint"):
            lines[other[0]] += (
                f" · same title and first author: [{item.type or 'record'}]({item.id}), "
                f"{item.cited_by_count} citations"
            )
        else:
            previous[key] = (len(lines), item.type)
            lines.append(item.line())
    return tuple(lines)


def works(record: Record, body: bytes) -> Summary:
    payload = obj(body)
    single = record.kind == "oa_work"
    works = [_Work.model_validate(r) for r in ([payload] if single else payload["results"])]
    if single:
        _identity(record, works[0].id, works[0].doi)
    fields = _work_lines(works[:12])
    if len(works) > 12:
        fields += (f"Showing 12 of {len(works)} records on this page.",)
    return Summary(
        "OpenAlex · " + (works[0].title if single else record.key),
        fields or ("No matching works.",),
        ("publication date", "authors", "OpenAlex cited_by_count"),
    )


def authors(record: Record, body: bytes) -> Summary:
    payload = obj(body)
    single = record.kind == "oa_author"
    rows = [payload] if single else payload["results"]
    fields = []
    for row in rows[:12]:
        author = _Author.model_validate(row)
        if single:
            _identity(record, author.id)
        institutions = ", ".join(
            i.display_name for i in author.last_known_institutions or () if i.display_name
        )
        h = author.summary_stats.h_index
        fields.append(
            " · ".join(
                filter(
                    None,
                    (
                        f"[{author.display_name}]({author.id})",
                        f"h-index {h if h is not None else 'unavailable'}",
                        # The question "h-index and total citations" asks for both (2026-11-26).
                        f"{author.cited_by_count:,} citations"
                        if author.cited_by_count is not None
                        else "",
                        f"{author.works_count:,} works" if author.works_count is not None else "",
                        "Last known institutions: " + (institutions or "not supplied"),
                        author.orcid,
                        "Index updated " + author.updated_date[:10] if author.updated_date else "",
                    ),
                )
            )
        )
    if len(rows) > 12:
        fields.append(f"Showing 12 of {len(rows)} author matches on this page.")
    return Summary(
        "OpenAlex authors · " + record.key,
        tuple(fields) or ("No matching authors.",),
        ("OpenAlex h-index", "citations", "works", "last known institutions"),
    )


def preprints(record: Record, body: bytes) -> Summary:
    root = fromstring(body)
    if root.tag != "{" + _ATOM["a"] + "}feed":
        raise ValueError("Expected an Atom feed")
    lines = []
    entries = root.findall("a:entry", _ATOM)
    for entry in entries[:15]:
        identifier = _text(entry, "a:id")
        item = paper(identifier)
        title = _text(entry, "a:title")
        published = _text(entry, "a:published")
        if not item or not title or not published:
            raise ValueError("Incomplete arXiv entry or query error")
        primary = entry.find("arxiv:primary_category", _ATOM)
        category = primary.get("term") if primary is not None else None
        names = [_text(a, "a:name") for a in entry.findall("a:author", _ATOM)]
        author = ", ".join(names[:3]) + (" et al." if len(names) > 3 else "")
        lines.append(
            f"[{title}](https://arxiv.org/abs/{item.identifier}{item.version}) "
            f"· submitted {published} "
            f"· primary {category or 'unspecified'} · {author}"
        )
    if len(entries) > 15:
        lines.append(f"Showing 15 of {len(entries)} submissions on this page.")
    if not entries and root.findtext("{http://a9.com/-/spec/opensearch/1.1/}totalResults") is None:
        raise ValueError("Incomplete arXiv response")
    return Summary(
        "arXiv · " + record.key,
        tuple(lines) or ("No submissions on this page.",),
        ("v1 submission time", "primary category", "authors"),
    )
