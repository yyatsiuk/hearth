"""Remember text that actually became visible during the permitted scroll pass."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any

from playwright.async_api import CDPSession, Error, Page

from hearth.engine.cdp_reply import send_unwrapped
from hearth.engine.snapshot import STYLES, _Nodes, _RawSnapshot, decode_snapshot
from hearth.engine.snapshot_articles import ArticleHistory, remember_articles
from hearth.models import Mode

log = logging.getLogger(__name__)
_NEEDS_HISTORY = """mode => {
  if (document.querySelectorAll('article[id]').length >= 2) return true;
  const excluded = 'button,svg,script,style,template,noscript,head'
      + (mode === 'main' ? ',nav,footer' : '');
  // Most static docs have no reveal targets; avoid transferring a second full DOM.
  return [...document.querySelectorAll('body *')].some(element => {
    if (element.shadowRoot || ['IFRAME', 'FRAME'].includes(element.tagName)) return true;
    if (element.closest(excluded)) return false;
    const text = element.textContent.trim();
    return (element.tagName === 'PRE' && text && /^[\\s~$>#_]*$/.test(text))
        || (text.length >= 80 && getComputedStyle(element).opacity === '0');
  });
}"""
_VISIBLE = """function() {
  const r = this.getBoundingClientRect();
  if (!r.width || !r.height || r.bottom <= 0 || r.top >= innerHeight ||
      r.right <= 0 || r.left >= innerWidth) return false;
  for (let e = this; e; e = e.parentElement) {
    const s = getComputedStyle(e);
    if (s.display === 'none' || s.visibility !== 'visible' || Number(s.opacity) === 0)
      return false;
  }
  return true;
}"""
_IN_VIEW = """function() {
  // A slide-in starts outside the viewport; preserve its delayed animation grace.
  for (let e = this; e; e = e.parentElement) {
    if (getComputedStyle(e).transform !== 'none') return true;
  }
  const r = this.getBoundingClientRect();
  return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight
      && r.right > 0 && r.left < innerWidth;
}"""


def _content_signals(raw: _RawSnapshot, nodes: _Nodes, mode: Mode) -> tuple[list[int], set[int]]:
    excluded: list[bool] = []
    lengths: list[int] = []
    has_text: list[bool] = []
    substantive: list[bool] = []
    discarded = {"button", "svg", "script", "style", "template", "noscript", "head"}
    if mode == "main":
        discarded |= {"nav", "footer"}
    for index, parent in enumerate(nodes.parentIndex):
        if index and not 0 <= parent < index:
            raise ValueError("Invalid snapshot parent index")
        # The distiller discards these; SVG license comments/nav caused waits on Rust/Vue docs.
        excluded.append(
            raw.string(nodes.nodeName[index]).lower() in discarded
            or (index > 0 and excluded[parent])
        )
        text = (
            raw.string(nodes.nodeValue[index])
            if nodes.nodeType[index] == 3 and not excluded[-1]
            else ""
        )
        lengths.append(len(text))
        has_text.append(bool(text.strip()))
        substantive.append(bool(text.strip(" \n\t\r~$>#_")))
    for index in reversed(range(1, len(lengths))):
        lengths[nodes.parentIndex[index]] += lengths[index]
        has_text[nodes.parentIndex[index]] |= has_text[index]
        substantive[nodes.parentIndex[index]] |= substantive[index]
    # A lazy code editor can initially contain only its shell prompt (Stripe article eval).
    placeholders = {
        index
        for index, name in enumerate(nodes.nodeName)
        if raw.string(name).lower() == "pre"
        and not excluded[index]
        and has_text[index]
        and not substantive[index]
    }
    return lengths, placeholders


def _candidate_ids(value: Mapping[str, Any], mode: Mode = "main") -> tuple[int, ...]:
    """Scan columnar values once without building another full immutable DOM."""
    raw = _RawSnapshot.model_validate(value)
    candidates: list[int] = []
    for doc in raw.documents:
        nodes = doc.nodes
        lengths, placeholders = _content_signals(raw, nodes, mode)
        for index, styles in zip(doc.layout.nodeIndex, doc.layout.styles, strict=True):
            # Animate-in prose can be hidden again on return to the top (GitHub Next eval).
            if (
                index in placeholders
                or (
                    len(styles) > 2
                    and raw.string(styles[2]) == "0"
                    and nodes.nodeType[index] != 3
                    and lengths[index] >= 80
                )
            ) and nodes.backendNodeId:
                candidates.append(nodes.backendNodeId[index])
                if len(candidates) == 16:
                    return tuple(candidates)
    return tuple(candidates)


def _has_article_stream(value: Mapping[str, Any]) -> bool:
    raw = _RawSnapshot.model_validate(value)
    nodes = raw.documents[0].nodes
    count = 0
    for index, name in enumerate(nodes.nodeName):
        if raw.string(name).lower() == "article":
            attrs = nodes.attributes[index]
            if any(
                raw.string(key) == "id" and raw.string(value)
                for key, value in zip(attrs[::2], attrs[1::2], strict=True)
            ):
                count += 1
                if count >= 2:
                    return True
    return False


class RevealTracker:
    def __init__(self, page: Page, mode: Mode = "main") -> None:
        self.page = page
        self.mode = mode
        self.session: CDPSession | None = None
        self.candidates: tuple[tuple[int, str], ...] = ()
        self.visible: frozenset[int] = frozenset()
        self.articles = ArticleHistory()

    async def __aenter__(self) -> RevealTracker:
        if not await self.page.evaluate(_NEEDS_HISTORY, self.mode):
            return self
        session = await self.page.context.new_cdp_session(self.page)
        self.session = session
        try:
            raw = await send_unwrapped(
                session, "DOMSnapshot.captureSnapshot", {"computedStyles": list(STYLES)}
            )
            candidates = []
            await self._remember(raw)
            for backend_id in await asyncio.to_thread(_candidate_ids, raw, self.mode):
                remote = await session.send("DOM.resolveNode", {"backendNodeId": backend_id})
                if identifier := remote["object"].get("objectId"):
                    candidates.append((backend_id, identifier))
            self.candidates = tuple(candidates)
            return self
        except (Error, ValueError):
            await session.detach()
            raise

    async def observe(self, deadline: float) -> None:
        if self.session is None:
            return
        if self.articles.articles and time.monotonic() < deadline:
            raw = await send_unwrapped(
                self.session, "DOMSnapshot.captureSnapshot", {"computedStyles": list(STYLES)}
            )
            await self._remember(raw)
        for identifier, remote in self.candidates:
            if time.monotonic() >= deadline:
                break
            if identifier in self.visible:
                continue
            try:
                result = await self.session.send(
                    "Runtime.callFunctionOn",
                    {
                        "objectId": remote,
                        "functionDeclaration": _VISIBLE,
                        "returnByValue": True,
                    },
                )
                if result.get("result", {}).get("value") is True:
                    self.visible |= {identifier}
            except Error as exc:
                log.debug("Scroll observation target disappeared (%s)", type(exc).__name__)

    @property
    def observing(self) -> bool:
        """Whether scroll steps must pause for reveal candidates or remembered articles."""
        return self.session is not None

    async def needs_grace(self, deadline: float) -> bool:
        if self.articles.articles:
            return True
        if self.session is None:
            return False
        for identifier, remote in self.candidates:
            if time.monotonic() >= deadline:
                break
            if identifier in self.visible:
                continue
            try:
                result = await self.session.send(
                    "Runtime.callFunctionOn",
                    {"objectId": remote, "functionDeclaration": _IN_VIEW, "returnByValue": True},
                )
                if result.get("result", {}).get("value") is True:
                    return True
            except Error as exc:
                log.debug("Reveal candidate disappeared (%s)", type(exc).__name__)
        return False

    async def _remember(self, raw: Mapping[str, Any]) -> None:
        if not self.articles.articles and not await asyncio.to_thread(_has_article_stream, raw):
            return
        assert self.session is not None
        snapshot = await asyncio.to_thread(decode_snapshot, raw, url=self.page.url)
        self.articles = await asyncio.to_thread(remember_articles, snapshot.root, self.articles)

    async def __aexit__(self, *exc: object) -> None:
        if self.session:
            try:
                await self.session.detach()
            except Error as error:
                log.debug("Scroll observation session closed (%s)", type(error).__name__)
