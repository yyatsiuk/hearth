"""Reproduce the single-page request whose characters, rows or PDF pages are being paged."""

import json
import shlex
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from hearth.models import Document, ScrapeOptions
from hearth.tools.caller import command, save_step, words

type Value = str | int | float | bool
_request: ContextVar[dict[str, Value] | None] = ContextVar("paged_read", default=None)
# The reading choices that change what a saved copy holds, or whether the read succeeds.
_SAVED = ("first_page", "mode", "browser", "browser_http", "fallback", "timeout_s")
# In the document's `meta` when it was read from a page that was still loading (early_answer.py).
READ_WHILE_LOADING = "read_while_loading"


@contextmanager
def paginating(
    url: str,
    options: ScrapeOptions,
    *,
    section: str | None = None,
    query: str | None = None,
    max_chars: int | None = None,
    browser: str = "auto",
    local: bool = False,
) -> Iterator[None]:
    # Carry the view and the reader choices. A continuation uses the acquired copy even
    # when the initial request refreshed it. A save has no subsequent page of inline text.
    values = {
        "url": url,
        "section": section,
        "query": query,
        "first_page": options.first_page if options.first_page != 1 else None,
        "mode": options.mode if options.mode != "main" else None,
        "max_chars": max_chars,
        "timeout_s": options.timeout_s,
        "fallback": options.fallback,
        "browser": browser if browser != "auto" else None,
        "browser_recovery": options.browser_recovery,
        "browser_http": options.browser_http,
        "images": options.include_images or None,
        "screenshots": options.screenshots or None,
        "allow_local": local or None,
    }
    token = _request.set({k: v for k, v in values.items() if v is not None})
    try:
        yield
    finally:
        _request.reset(token)


def still_loading(document: Document) -> bool:
    """Whether the page can hold more than this reading: the reply never calls it whole."""
    return READ_WHILE_LOADING in document.meta


def full_requested() -> bool:
    """The current scrape explicitly requested the surrounding page content."""
    request = _request.get()
    return request is not None and request.get("mode") == "full"


def save_call(path: str, *, rows: bool = False) -> str:
    """`save` for the page being read, with the choices its copy needs."""
    request = _request.get() or {}
    choices = ", query=query" if rows else ""
    choices += "".join(f", {key}={json.dumps(request[key])}" for key in _SAVED if key in request)
    return save_step(path, choices=choices)


def next_read(
    *,
    offset: int | None = None,
    first_page: int | None = None,
    max_chars: int | None = None,
    without_query: bool = False,
    whole_page_picture: bool = False,
) -> str | None:
    """A complete invocation for a single-page caller; aggregates use their compact hints."""
    original = _request.get()
    if original is None:
        return None
    args = dict(original)
    if without_query or whole_page_picture:
        args.pop("query", None)
    if max_chars is not None:
        args["max_chars"] = max_chars
    if first_page is not None:
        # Heading numbers and character offsets start over in the new PDF window.
        args.pop("section", None)
        args["first_page"] = first_page
    elif offset is not None:
        args["offset"] = offset
    if whole_page_picture:
        args["screenshots"] = True
    tool = command()
    cli = ["hearth", tool, str(args["url"])]
    for key, value in args.items():
        if key == "url":
            continue
        if key == "mode":
            cli.append("--full")
        elif isinstance(value, bool):
            cli.append(("--" if value else "--no-") + key.replace("_", "-"))
        else:
            flag = "timeout" if key == "timeout_s" else key.replace("_", "-")
            cli.extend(("--" + flag, str(value)))
    return words(tool + " " + json.dumps(args, ensure_ascii=False), shlex.join(cli))
