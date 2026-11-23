"""Edition-level book metadata and search-indexed release facts, with missing fields explicit."""

from pydantic import BaseModel, Field

from hearth.engine.adapters.official_data import obj
from hearth.engine.adapters.official_queries import Record
from hearth.engine.adapters.official_text import Summary


class _Chapter(BaseModel):
    title: str
    label: str = ""
    pagenum: str = ""


class _Name(BaseModel):
    name: str | None = None


class _Edition(BaseModel):
    title: str
    key: str = ""
    publish_date: str | None = None
    publishers: tuple[str | _Name, ...] = ()
    authors: tuple[_Name, ...] = ()
    table_of_contents: tuple[_Chapter, ...] = ()


def book(record: Record, body: bytes) -> Summary:
    data = obj(body)
    if record.kind == "book" and not data:
        return Summary(
            "Open Library · " + record.key,
            ("No matching edition in the catalog.",),
            ("ISBN or edition identifier",),
        )
    edition = _Edition.model_validate(data[record.key] if record.kind == "book" else data)
    if (
        record.kind == "edition"
        and record.key.startswith("OL")
        and edition.key != "/books/" + record.key
    ):
        raise ValueError("Different Open Library edition")
    fields = [
        f"Open Library · {record.key} · published {edition.publish_date or 'date not supplied'}"
    ]
    names = ", ".join(author.name for author in edition.authors if author.name)
    publishers = ", ".join(
        filter(None, (p if isinstance(p, str) else p.name for p in edition.publishers))
    )
    if names or publishers:
        fields.append(" · ".join(filter(None, (names, publishers))))
    chapters = [
        f"{c.label} {c.title}".strip() + (f" (p. {c.pagenum})" if c.pagenum else "")
        for c in edition.table_of_contents
    ]
    fields += ["Contents", *chapters] if chapters else ["Contents not supplied for this edition."]
    return Summary(edition.title, tuple(fields), ("edition", "publication", "contents"))


class _Downloads(BaseModel):
    weekly: int | None = Field(default=None, ge=0)


class _Package(BaseModel):
    name: str
    version: str
    date: str | None = None
    license: str | None = None
    links: dict[str, str] = Field(default_factory=dict)


class SearchEntry(BaseModel):
    package: _Package
    downloads: _Downloads = Field(default_factory=_Downloads)
    updated: str | None = None

    def facts(self, *, weekly: bool = True) -> str:
        p = self.package
        repo = p.links.get("repository", "").removeprefix("git+")
        parts = [
            f"Latest version: {p.version}",
            f"Published: {p.date}" if p.date else "",
            f"License: {p.license}" if p.license else "",
            f"Weekly downloads: {self.downloads.weekly}"
            if weekly and self.downloads.weekly is not None
            else "",
            f"Index updated {self.updated}" if self.updated else "",
            f"Repository: {repo}" if repo else "",
        ]
        return " · ".join(filter(None, parts))


class PackageSearch(BaseModel):
    objects: tuple[SearchEntry, ...]
    total: int | None = None


def npm_search(record: Record, body: bytes) -> Summary:
    result = PackageSearch.model_validate_json(body)
    rows = [f"{r.package.name} · {r.facts()}" for r in result.objects[:12]]
    if len(result.objects) > 12:
        rows.append(f"Showing 12 of {len(result.objects)} rows on this page.")
    return Summary(
        "npm registry search · " + record.key,
        tuple(rows) or ("No matching packages.",),
        ("version", "release date", "weekly downloads", "license", "repository"),
    )
