"""Name the data files a page links when a question matches none of its text."""

import re
from collections.abc import Iterator
from urllib.parse import SplitResult, parse_qsl, unquote, unquote_plus, urlsplit

from hearth.output.sections import fence_after_line, sections
from hearth.output.untrusted_line import untrusted_line, untrusted_url
from hearth.reply_memo import per_reply
from hearth.text.urls import normalize_url
from hearth.tools.caller import words

# Consume inline code first: a Markdown link written inside it is an example.
_LINK = re.compile(
    r"(?<!`)(?P<ticks>`+)(?!`)[\s\S]*?(?<!`)(?P=ticks)(?!`)"
    r"|(?<![!\\])\[(?P<label>[^\]\n]*)\]\(\s*<?(?P<address>https?://[^\s)>]+)>?(?=\s|\))"
)
_FORMAT_LABEL = re.compile(r"\b(?:csv|tsv|xlsx?|excel)\b", re.I)
_DOWNLOAD = re.compile(r"\bdownloads?\b", re.I)
_REDIRECT = {"go", "open", "out", "redirect", "track"}
_TABLE_TYPES = {"csv", "tsv", "xls", "xlsx"}
_DOCUMENT_SUFFIXES = (".pdf", ".json", ".xml", ".yaml", ".yml")
_DATA_SUFFIXES = (".csv", ".tsv", ".xlsx", ".xls", ".tsv.gz", ".csv.gz")
MAX_DOWNLOADS = 3
# Whatever `_rank` offers, its decoded address holds one of these, so no other link needs
# to be normalised. A new way to rank a link adds its word here.
_MAY_OFFER = re.compile(r"csv|tsv|xls|zip|pdf|json|xml|yaml|yml|download|data|export")


def _prose_links(markdown: str) -> Iterator[re.Match[str]]:
    """Keep link positions in the original Markdown for matching their download section."""
    start = offset = 0
    fence: str | None = None
    for line in markdown.splitlines(keepends=True):
        after = fence_after_line(fence, line.rstrip("\r\n"))
        end = offset + len(line)
        if fence or after or not line.strip() or line.startswith(("    ", "\t")):
            yield from _LINK.finditer(markdown, start, offset)
            start = end
        fence, offset = after, end
    yield from _LINK.finditer(markdown, start)


def _target(address: str, page: SplitResult) -> SplitResult | None:
    # S4: an opaque tracking token contained the letters "Csv". Only the file ending or
    # a same-host data endpoint identifies a download. Never truncate a long address.
    if len(address) > 200 or "#" in address:
        return None
    try:
        url = urlsplit(normalize_url(address))
        if url == page:
            return None
    except ValueError:
        return None
    params = parse_qsl(url.query)
    # A link carrying another destination can have a credible label or file extension.
    if any(v.lstrip().lower().startswith(("http:", "https:", "//")) for _, v in params):
        return None
    path = unquote(url.path).lower()
    if "://" in path or (url.hostname != page.hostname and _REDIRECT.intersection(path.split("/"))):
        return None
    return url


def _document_file(path: str, label: str) -> bool:
    return path.endswith(_DOCUMENT_SUFFIXES) or (
        "/pdf/" in path and bool(re.search(r"\bdownload pdf\b", label, re.I))
    )


def _rank(url: SplitResult, label: str, page_host: str | None, in_downloads: bool) -> int | None:
    path = unquote(url.path).lower()
    segments = path.strip("/").split("/")
    if path.endswith(_DATA_SUFFIXES) or (path.endswith(".zip") and _FORMAT_LABEL.search(label)):
        return 0
    offered = in_downloads or _DOWNLOAD.search(label) or "download" in segments
    if offered and _document_file(path, label):
        return 2
    if url.hostname != page_host:
        return None
    if segments[-1] in _TABLE_TYPES or any(
        k.lower() in {"format", "type", "filetype"} and v.lower() in _TABLE_TYPES
        for k, v in parse_qsl(url.query)
    ):
        return 0
    named_format = _FORMAT_LABEL.search(label)
    if ("downloads" in segments[:-1] and named_format) or (
        segments[-1] in {"data", "download", "export"}
        and (named_format or re.search(r"\b(?:download|export) (?:the )?data\b", label, re.I))
    ):
        return 1
    return None


@per_reply
def data_downloads(markdown: str, page_url: str) -> tuple[tuple[str, str], ...]:
    """Up to three distinct links, preferring table files and data endpoints over PDFs."""
    try:
        page = urlsplit(normalize_url(page_url))
    except ValueError:
        return ()
    found: dict[str, tuple[int, str]] = {}
    # Offer PDFs in a downloads section (S14) or with an explicit download label,
    # not incidental citations on an article or a reference manual.
    regions = (
        [(s.start, s.end) for s in sections(markdown) if _DOWNLOAD.search(s.title)]
        if _DOWNLOAD.search(markdown)
        else []
    )
    for match in _prose_links(markdown):
        if match["address"] is None:
            continue
        label, address = match["label"], match["address"]
        if address in found or not _MAY_OFFER.search(unquote_plus(address).lower()):
            continue
        if (url := _target(address, page)) is None:
            continue
        in_downloads = any(start <= match.start() < end for start, end in regions)
        if (rank := _rank(url, label, page.hostname, in_downloads)) is not None:
            # The line sits outside the untrusted block: keep only a short label.
            found[address] = rank, untrusted_line(label, 30)
    ranked = sorted(found.items(), key=lambda item: item[1][0])
    # If a table is offered, keep the instruction about its values focused on those links.
    candidates = [(addr, item) for addr, item in ranked if item[0] < 2] or ranked
    return tuple((label, addr) for addr, (_, label) in candidates[:MAX_DOWNLOADS])


def downloads_line(markdown: str, page_url: str) -> str:
    links = data_downloads(markdown, page_url)
    if not links:
        return ""
    named = "; ".join(
        f"{label or 'download'}: {untrusted_url(address)}" for label, address in links
    )
    if _document_file(unquote(urlsplit(links[0][1]).path).lower(), links[0][0]):
        step = words("Use scrape(url) to read a file.", "Use hearth scrape URL to read a file.")
        return f"The page links downloadable files ({named}). {step}"
    return f"The page links data downloads ({named}); scrape one to read its values."
