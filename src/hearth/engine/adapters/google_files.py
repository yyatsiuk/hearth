"""Public Google Docs, Sheets, Slides and Drive files, read through their own export addresses.

The page a person copies draws its text on a canvas or behind a script, while Google serves
the same public file without sign-in. It is fetched by the direct reader, anonymously, and read
by the reader of its format; the reply keeps the address the person gave.
"""

import asyncio
import re
from dataclasses import dataclass, replace
from urllib.parse import parse_qs, urlencode, urlsplit

from hearth.engine.adapters.source import clean_markdown
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.engine.direct.resources import decode_text, from_raw
from hearth.engine.document.assemble import stats
from hearth.models import BlockInfo, Document, ScrapeOptions, Status

# Published copies are `/d/e/...`: ordinary pages, and "e" is shorter than any file id.
_ID = r"[A-Za-z0-9_-]{15,}"
_PATH = re.compile(
    rf"^/(?P<kind>document|spreadsheets|presentation|file)(?:/u/\d+)?/d/(?P<id>{_ID})"
    r"(?:/(?:edit|view|preview|copy|htmlview|mobilebasic)?)?$"
)
_HOSTS = {"document": "docs", "spreadsheets": "docs", "presentation": "docs", "file": "drive"}
_CONFIRM = re.compile(r'virus scan warning|id="download-form"|uc-download-link', re.I)


@dataclass(frozen=True, slots=True)
class Target:
    kind: str  # document, spreadsheets, presentation, file, or open (kind not yet known)
    address: str  # what to fetch


def target(url: str) -> Target | None:
    """The file behind a copied Google address; None for any other page."""
    try:
        parts = urlsplit(url)
        query = parse_qs(parts.query)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    keyed = {"resourcekey": query["resourcekey"][0]} if "resourcekey" in query else {}
    if (
        host == "drive.google.com"
        and re.fullmatch(r"(?:/u/\d+)?/open", parts.path)
        and re.fullmatch(_ID, query.get("id", [""])[0])
    ):
        return Target("open", url)
    found = _PATH.match(parts.path)
    if found is None or host != f"{_HOSTS[found['kind']]}.google.com":
        return None
    kind, ident = found["kind"], found["id"]
    if kind == "file":
        asked = urlencode({"export": "download", "id": ident, **keyed})
        return Target(kind, f"https://drive.google.com/uc?{asked}")
    base = f"https://docs.google.com/{kind}/d/{ident}/export"
    if kind == "presentation":
        base, form = f"{base}/pptx", {}
    elif kind == "document":
        form = {"format": "md"}
    else:
        gid = parse_qs(parts.fragment).get("gid") or query.get("gid")
        form = {"format": "csv", "gid": gid[0]} if gid else {"format": "xlsx"}
    extra = urlencode({**form, **keyed})
    return Target(kind, f"{base}?{extra}" if extra else base)


def _refused(raw: RawResource, status: Status, kind: str, evidence: str, step: str) -> Document:
    return Document(
        url=raw.url,
        final_url=raw.url,
        status=status,
        http_status=raw.status,
        tier="direct",
        fetched_at=raw.fetched_at,
        block=BlockInfo(kind=kind, evidence=evidence, suggestion=step),
    )


def _web_page(raw: RawResource) -> bool:
    """A page of Google's own: a user's HTML file arrives as an attachment."""
    mime = raw.headers.get("content-type", "").partition(";")[0].strip().lower()
    attached = raw.headers.get("content-disposition", "").lower().startswith("attachment")
    return mime == "text/html" and not attached


def _document(
    raw: RawResource, found: Target, options: ScrapeOptions, deadline: float
) -> Document | None:
    """The reply for the fetched bytes; None leaves the address to the ordinary readers."""
    if raw.status in {401, 403} or urlsplit(raw.final_url).hostname == "accounts.google.com":
        return _refused(
            raw,
            "login_wall",
            "login_wall",
            "Google asks for a sign-in: the file is not shared publicly.",
            "Ask its owner to share it with anyone who has the link.",
        )
    if 200 <= raw.status < 300 and _web_page(raw):
        if _CONFIRM.search(decode_text(raw)):
            return _refused(
                raw,
                "unsupported",
                "download_confirm",
                "Google Drive asks to confirm this download (too large to scan for viruses).",
                "Open the address in a browser and confirm the download yourself.",
            )
        return _refused(
            raw,
            "error",
            "no_file",
            "Google sent a web page instead of the file.",
            "Try again later, or open the address in a browser.",
        )
    # The export address redirects to a short-lived one, which is no use to the caller.
    named = replace(raw, final_url=raw.url)
    document = from_raw(named, deadline=deadline, first_page=options.first_page)
    if document is None or found.kind != "document" or not document.ok:
        return document
    # Pictures arrive as data: addresses inside the Markdown; cleaning drops them.
    markdown, links = clean_markdown(decode_text(raw), raw.url, options)
    markdown = markdown.strip()
    return document.model_copy(
        update={
            "markdown": markdown,
            "links": links,
            "stats": stats(markdown),
            "meta": {},  # prose with commas is not a table
        }
    )


async def read(
    direct: DirectClient, url: str, options: ScrapeOptions, deadline: float
) -> tuple[Document, RawResource] | None:
    """The file at a Google address with the bytes it came from; None: not one of these."""
    found = target(url)
    if found is None:
        return None
    if found.kind == "open":
        # One request without following: the redirect says which kind of file the id names.
        first = await direct.fetch_data(url, timeout=options.budget_s)
        named = target(first.headers.get("location", ""))
        ident = parse_qs(urlsplit(url).query)["id"][0]
        found = named or target(f"https://drive.google.com/file/d/{ident}/view")
        assert found is not None  # the id was matched by the same pattern
    raw = await direct.fetch(found.address, timeout=options.budget_s)
    raw = replace(raw, url=url)
    document = await asyncio.to_thread(_document, raw, found, options, deadline)
    return None if document is None else (document, replace(raw, final_url=url))
