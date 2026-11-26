"""Represent only documented public controls. Unsupported projections keep the original page."""

import re
from urllib.parse import quote, unquote, urlencode

from hearth.engine.adapters.official_queries import Record

OA = "https://api.openalex.org/"
WORK_FIELDS = (
    "id,doi,title,type,publication_date,cited_by_count,authorships,primary_location,updated_date"
)
AUTHOR_FIELDS = (
    "id,display_name,orcid,works_count,cited_by_count,summary_stats,last_known_institutions,"
    "updated_date"
)
BOOKS = "https://openlibrary.org/api/books?"
ATOM = "https://export.arxiv.org/api/query?"
NPM_SEARCH = "https://registry.npmjs.org/-/v1/search?"
_DOI = r"10\.\d{4,9}/[^\s?#\\]{1,240}"
_ISBN = r"(?:97[89]\d{10}|\d{9}[\dX])"
_SIZE = r"[1-9]\d?|100"


def openalex(host: str, path: str, q: dict[str, str], _url: str) -> Record | None:
    path = unquote(path)
    entity = path.strip("/")
    if host == "doi.org" and re.fullmatch(_DOI, entity, re.I):
        entity = "works/doi:" + entity
    elif host == "doi.org":
        return None
    if re.fullmatch(r"[WA]\d+", entity, re.I):
        entity = ("works/" if entity[0].upper() == "W" else "authors/") + entity.upper()
    collection, _, key = entity.partition("/")
    if collection not in {"authors", "works"}:
        return None
    fields = AUTHOR_FIELDS if collection == "authors" else WORK_FIELDS
    q = q.copy()
    if q.pop("select", fields) != fields:
        return None
    if key:
        pattern = r"A\d+" if collection == "authors" else rf"W\d+|(?:doi:|https://doi.org/){_DOI}"
        if not re.fullmatch(pattern, key, re.I) or q or {"..", "."}.intersection(key.split("/")):
            return None
        key = re.sub(r"^(?:doi:|https://doi.org/)", "doi:", key, flags=re.I)
        endpoint = OA + collection + "/" + quote(key, safe="/:") + "?select=" + fields
        return Record("oa_author" if collection == "authors" else "oa_work", key, endpoint)
    return _oa_list(collection, q, fields)


def _oa_list(collection: str, q: dict[str, str], fields: str) -> Record | None:
    if not q.keys() <= {"search", "filter", "sort", "per-page", "per_page", "page"} or not (
        q.get("filter") or q.get("search")
    ):
        return None
    if "per-page" in q and "per_page" in q:
        return None
    size = q.pop("per-page", q.pop("per_page", "10"))
    if not re.fullmatch(_SIZE, size) or not re.fullmatch(r"[1-9]\d{0,2}", q.get("page", "1")):
        return None
    if any(not v.strip() or len(v) > 500 for v in q.values()):
        return None
    endpoint = OA + collection + "?" + urlencode({**q, "per_page": size, "select": fields})
    return Record("oa_" + collection, q.get("filter") or q["search"], endpoint)


def books(host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    key = ""
    if (
        path == "/api/books"
        and q.keys() == {"bibkeys", "format", "jscmd"}
        and q["format"] == "json"
        and q["jscmd"] == "data"
    ):
        key = q["bibkeys"]
    elif not q and (m := re.fullmatch(r"/books/(OL\d+M)(?:/[\w.-]+)?", path)):
        key = "OLID:" + m[1]
    elif not q and (m := re.fullmatch(r"/isbn/(" + _ISBN + r")(?:\.json)?", path)):
        key = "ISBN:" + m[1]
    elif path in {"/search", "/search.json"} and q.keys() == {"isbn"}:
        key = "ISBN:" + q["isbn"]
    elif (
        path in {"/search", "/search.json"}
        and q.keys() == {"q"}
        and (m := re.fullmatch("isbn:(" + _ISBN + ")", q["q"], re.I))
    ):
        key = "ISBN:" + m[1]
    if re.fullmatch(r"ISBN:" + _ISBN + r"|OLID:OL\d+M", key):
        return Record(
            "book", key, BOOKS + urlencode({"bibkeys": key, "format": "json", "jscmd": "data"})
        )
    if not q and path.endswith(".json"):
        # These are Editions API documents (different schema from the Books API).
        prefix, identifier = path.removesuffix(".json").rsplit("/", 1)
        if (prefix == "/isbn" and re.fullmatch(_ISBN, identifier)) or (
            prefix == "/books" and re.fullmatch(r"OL\d+M", identifier)
        ):
            return Record("edition", identifier, url)
    return None


def _form_terms(q: dict[str, str]) -> str | None:
    clauses = []
    for i in range(5):
        term = q.pop(f"terms-{i}-term", "").strip()
        if not term:
            break
        op = q.pop(f"terms-{i}-operator", "AND")
        field = q.pop(f"terms-{i}-field", "")
        if op != "AND" or field not in {"title", "abstract", "all"}:
            return None
        if re.fullmatch(r'[\w.-]+|"[\w .-]+"', term):
            clauses.append({"title": "ti", "abstract": "abs", "all": "all"}[field] + ":" + term)
        else:
            return None
    return " AND ".join(clauses) if clauses and not q else None


def preprints(host: str, path: str, q: dict[str, str], _url: str) -> Record | None:  # noqa: PLR0911
    if path == "/search/advanced" and host == "arxiv.org":
        q = q.copy()
        for k, allowed in {
            "advanced": {"1", ""},
            "date-filter_by": {"all_dates"},
            "date-date_type": {"submitted_date", "submitted_date_first", "announced_date_first"},
            "date-year": {""},
            "date-from_date": {""},
            "date-to_date": {""},
            "classification-include_cross_list": {"include"},
            "classification-physics_archives": {"all"},
            "abstracts": {"show", "hide"},
        }.items():
            if k in q and q.pop(k) not in allowed:
                return None
        order = q.pop("order", "")
        # v1 submission and last revision are different Atom fields.
        sort = {"-submitted_date_first": "submittedDate", "-submitted_date": "lastUpdatedDate"}.get(
            order
        )
        size = q.pop("size", "50")
        archives = {
            "computer_science": "cs",
            "mathematics": "math",
            "statistics": "stat",
            "economics": "econ",
            "eess": "eess",
            "q_finance": "q-fin",
            "q_biology": "q-bio",
        }
        selected = []
        for checkbox, archive in archives.items():
            key = "classification-" + checkbox
            if q.get(key) == "y":
                q.pop(key)
                selected.append("cat:" + archive + ".*")
        if not sort or not (terms := _form_terms(q)):
            return None
        if selected:
            terms = "(" + " OR ".join(selected) + ") AND " + terms
        q = {"search_query": terms, "sortBy": sort, "sortOrder": "descending", "max_results": size}
    elif path != "/api/query" or host != "export.arxiv.org":
        return None
    if (
        q.keys() - {"search_query", "sortBy", "sortOrder", "start", "max_results"}
        or not q.get("search_query", "").strip()
        or len(q["search_query"]) > 1000
    ):
        return None
    if q.get("sortBy") not in {"submittedDate", "lastUpdatedDate"} or q.get(
        "sortOrder", "descending"
    ) not in {"ascending", "descending"}:
        return None
    if not re.fullmatch(_SIZE, q.get("max_results", "10")) or not re.fullmatch(
        r"0|[1-9]\d{0,3}", q.get("start", "0")
    ):
        return None
    return Record("preprints", q["search_query"], ATOM + urlencode(q))


def npm_search(host: str, path: str, q: dict[str, str], _url: str) -> Record | None:
    if path == "/search" and host in {"www.npmjs.com", "npmjs.com"} and q.keys() == {"q"}:
        q = {"text": q["q"]}
    elif path != "/-/v1/search" or host != "registry.npmjs.org":
        return None
    if not q.get("text", "").strip() or len(q["text"]) > 250 or q.keys() - {"text", "size", "from"}:
        return None
    size = q.get("size", "20")
    if not re.fullmatch(_SIZE, size) or not re.fullmatch(r"0|[1-9]\d{0,3}", q.get("from", "0")):
        return None
    return Record("npm_search", q["text"], NPM_SEARCH + urlencode({**q, "size": size}))


MATCHERS = {
    "api.openalex.org": openalex,
    "openalex.org": openalex,
    "doi.org": openalex,
    "arxiv.org": preprints,
    "export.arxiv.org": preprints,
    "openlibrary.org": books,
    "www.npmjs.com": npm_search,
    "npmjs.com": npm_search,
    "registry.npmjs.org": npm_search,
}
