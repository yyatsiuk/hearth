"""Page types visible in a search listing or reading, for attributing quoted values."""

import re

from hearth.models import Document, SearchResult
from hearth.search.features import host_kind
from hearth.search.result_copies import page_key


def page_kind(  # noqa: PLR0911 - one return per recognizable page type
    item: SearchResult, doc: Document | None
) -> str:
    """Report the page's genre only when a reader, listing or URL identifies it."""
    read = doc if doc and doc.ok else None
    host, path, _ = page_key(read.final_url if read else item.url)
    host = host.removeprefix("www.")
    parts = set(path.casefold().split("/")) | {host.split(".", 1)[0]}
    if host_kind(host, "forum") or host_kind(host, "qa") or parts & {"forum", "forums", "threads"}:
        return "forum"
    if parts & {"news", "newsroom"}:
        return "news"
    if parts & {"blog", "blogs"} or host_kind(host, "bloghost"):
        return "blog"
    if parts & {"shop", "store"} or (read and read.meta.get("product_source")):
        return "shop"
    if "directory" in parts or re.search(r"\breviews\s*(?:&|and)\s*directions\b", item.title, re.I):
        return "aggregator listing"
    if read and (read.meta.get("place_source") or read.markdown.startswith("**Place** ")):
        # A LocalBusiness record alone identifies a listing, not who maintains it.
        return "place listing · ownership unverified"
    if re.search(r"\bguide\b", item.title, re.I) or "guides" in parts:
        return "guide"
    return ""
