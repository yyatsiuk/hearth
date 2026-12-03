"""The result of asking named pages for passages, including how to retry unread pages."""

import json
import shlex
from collections.abc import Sequence
from typing import Literal

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.sources import receipt, usable
from hearth.daemon.reply_protocol import Reply
from hearth.models import Document, SearchResponse

type _Source = Literal["cli", "mcp"]


def _retries(urls: Sequence[str], query: str, source: _Source, room: int) -> str:
    def command(url: str, *, focused: bool) -> str:
        if source == "cli":
            args = ["hearth", "scrape", "--no-fallback", "--timeout", "120"]
            if focused:
                args.extend(("--query", query))
            return shlex.join([*args, "--", url])
        args_json = {"url": url, "timeout_s": 120, "fallback": False}
        if focused:
            args_json["query"] = query
        return "scrape " + json.dumps(args_json, ensure_ascii=False)

    for focused in (True, False):
        text = "\n".join(command(url, focused=focused) for url in urls)
        if len(text) <= room:
            return text
    # The original addresses themselves may be longer than the entire reply allowance.
    return "For each address, replace URL in:\n" + command("URL", focused=False)


def named_reply(
    response: SearchResponse, documents: Sequence[Document], max_chars: int, *, source: _Source
) -> Reply:
    docs = usable(documents, named=True)
    urls = [r.url for r in response.results]
    unread = [url for url, doc in zip(urls, docs, strict=True) if not doc.ok]
    # Reserve space for a retry without allowing a long question to crowd out good readings.
    retry = _retries(unread, response.query, source, max_chars // 3) if unread else ""
    text = render(response, docs, response.query, max_chars - len(retry) - bool(retry), named=True)
    if text:
        return Reply(text="\n".join(filter(None, (text, retry))))
    reason = (
        f"No passages selected within the {max_chars:,}-character reply limit."
        if any(doc.ok for doc in docs)
        else "No passages from the named pages."
    )
    status = reason + "\n" + receipt(response, docs)
    retry = _retries(urls, response.query, source, max_chars - len(status) - 1)
    return Reply(text=f"{status}\n{retry}", failed=True, tool_error=source == "mcp")
