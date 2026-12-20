"""Read only the declared public URL forms. Providers receive Documents and never fetch."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from hearth.engine.detect.verdict import standalone_verification
from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, Coverage, ReadTarget, Ref
from hearth.offers.cars.guides._evidence import MAKES, Status, batch, model_claims, slug
from hearth.offers.cars.read_limits import limit_note

type Parser = Callable[[CarQuery, Ref, str], Batch]
type AutoURL = Callable[[CarQuery], str | None]
type Role = Literal["guide", "terms"]
MODEL = rf"/(?:{MAKES})/[a-z0-9]+(?:-[a-z0-9]+)*"
_CHECK = re.compile(
    r"(?:verification failed|access denied|just a moment|checking your browser|"
    r"(?:please )?verify (?:that )?you(?: are|'re) (?:a )?human|security (?:check|verification))"
    r"\b",
    re.I,
)


def _unavailable(doc: Document) -> tuple[Status, str, str | None] | None:
    """The status, the reason and the person's next step (None: the status's usual one)."""
    if note := limit_note(doc):
        return note.status, note.reason, note.action
    failed = _page_state(doc)
    return (*failed, None) if failed else None


def _page_state(doc: Document) -> tuple[Status, str] | None:
    code = doc.http_status
    if doc.status in {"blocked", "login_wall", "consent_wall"} or code in {401, 403, 406}:
        return "refused", f"HTTP {code}" if code else "Access requires a human reader."
    if code == 402 or "possible_paywall" in doc.diagnostics.warnings:
        return "paywall", "Publisher restricts access to this page."
    if doc.status == "not_found" or code in {404, 410}:
        return "not_found", "Publisher page was not found."
    if doc.status == "unsupported":
        return "unsupported", "This document has no supported public pricing text."
    if not doc.ok or (code is not None and not 200 <= code < 300):
        return "error", "The public page could not be read."
    return _visible_failure(doc)


def _visible_failure(doc: Document) -> tuple[Status, str] | None:
    head = (doc.title or "").strip()
    lead = doc.markdown.lstrip("# \t\n")
    if (
        _CHECK.match(head)
        or any(_CHECK.match(line.lstrip("# *")) for line in lead.splitlines())
        or standalone_verification(head, lead[:1500], rendered=True)
    ):
        return "refused", "Publisher displayed an access or verification notice."
    if re.search(
        r"(?:subscribe|purchase (?:a |your )?subscription) to (?:continue|read|unlock)",
        lead[:700],
        re.I,
    ):
        return "paywall", "Publisher requires a subscription to read this page."
    if not lead:
        return "empty", "No visible pricing or offer terms on this read."
    return None


def explicit_only(q: CarQuery) -> None:
    return None


@dataclass(frozen=True, slots=True)
class ValueProvider:
    key: str
    host: str
    path: str
    role: Role
    reader: Parser
    auto_url: AutoURL = explicit_only

    def matches(self, url: str) -> bool:
        # Match the entire URL, including authority. None of these routes takes parameters.
        return bool(re.fullmatch(rf"https://{re.escape(self.host)}{self.path}", url, re.ASCII))

    def targets(self, q: CarQuery) -> tuple[ReadTarget, ...]:
        if q.kind != "value":
            return ()
        if q.urls:
            urls = q.urls
        elif not q.vin and (url := self.auto_url(q)):
            urls = (url,)
        else:
            return ()
        return tuple(
            ReadTarget(
                source=self.key,
                url=url,
                role="terms" if url.rstrip("/").endswith("/tools/current-offers") else self.role,
            )
            for url in urls
            if self.matches(url)
        )

    def _same_page(self, url: str, landed: str) -> bool:
        if not self.matches(landed):
            return False
        if self.key == "ford":
            return True  # The only two admitted addresses are aliases of the F-150 offer page.
        return url.rstrip("/") == landed.rstrip("/")

    def parse(self, q: CarQuery, target: ReadTarget, doc: Document) -> Batch:
        if not self.matches(target.url):
            return Batch(
                rows=(),
                coverage=(
                    Coverage(
                        source=self.key,
                        url=f"https://{self.host}/",
                        read_at=None,
                        status="unsupported",
                        reason="Unsupported public source URL.",
                    ),
                ),
            )
        if doc.fetched_at.utcoffset() is None:
            return Batch(
                rows=(),
                coverage=(
                    Coverage(
                        source=self.key,
                        url=target.url,
                        read_at=None,
                        status="error",
                        reason="Missing timezone on the source read.",
                    ),
                ),
            )
        ref = Ref(source=self.key, url=target.url, read_at=doc.fetched_at, locator="page")
        if (
            target.source != self.key
            or doc.url != target.url
            or (q.urls and target.url not in q.urls)
        ):
            return batch(
                ref, status="unsupported", reason="Document does not match the supplied source."
            )
        if unavailable := _unavailable(doc):
            status, reason, action = unavailable
            return batch(ref, status=status, reason=reason, action=action)
        if not self._same_page(target.url, doc.final_url):
            return batch(
                ref,
                status="unsupported",
                reason="Landed page differs from the requested model or route.",
            )
        return self._read(q, ref.model_copy(update={"url": doc.final_url}), doc)

    def _read(self, q: CarQuery, ref: Ref, doc: Document) -> Batch:
        if q.kind != "value" or q.vin:
            return batch(
                ref,
                status="unsupported",
                reason="This source publishes model values, not VIN appraisals.",
            )
        if not _topic_supported(q, self.key, ref.url):
            return batch(
                ref, status="unsupported", reason="This source page covers a different value topic."
            )
        if self.key == "caredge" and q.trim:
            return batch(
                ref,
                status="partial",
                reason="This CarEdge projection does not specify a trim.",
            )
        # The emitter escapes literal ampersands, note markers and numbered list openers.
        # Keep escaped pipes intact so a literal pipe can never introduce a table column.
        visible = re.sub(r"\\([&*\[\].)])", r"\1", doc.markdown)
        markdown = (f"# {' '.join(doc.title.split())}\n\n" if doc.title else "") + visible
        if self.key in {"kbb", "caredge"} and not _matching_guide(q, ref, markdown):
            return batch(
                ref,
                status="partial",
                reason="Guide heading and requested model or year did not match.",
            )
        return self.reader(q, ref, markdown)


def _topic_supported(q: CarQuery, key: str, url: str) -> bool:
    if q.topic in {None, "guide", "fair", "price"}:
        return True
    if key == "caredge":
        return (q.topic == "depreciation" and url.rstrip("/").endswith("/depreciation")) or (
            q.topic == "ownership_cost" and url.rstrip("/").endswith("/costs")
        )
    if key == "kbb":
        return q.topic == "depreciation"
    if key == "honda" and "/civic-sedan" in url:
        return q.topic == "msrp"
    return q.topic == "incentives" and key not in {"kbb", "caredge", "edmunds"}


def _matching_guide(q: CarQuery, ref: Ref, markdown: str) -> bool:
    fields = {c.field: c.value for c in model_claims(ref, markdown)}
    if not fields or any(
        selector and slug(selector) != slug(str(fields[key]))
        for key, selector in (("make", q.make), ("model", q.model))
    ):
        return False
    if q.years:
        year = fields.get("year")
        if not isinstance(year, int):
            return False
        lo, hi = q.years
        return (lo is None or lo <= year) and (hi is None or year <= hi)
    return True


def kbb_url(q: CarQuery) -> str | None:
    if q.effective_topic == "guide" and q.make and q.model and q.years and q.years[0] == q.years[1]:
        return f"https://www.kbb.com/{slug(q.make)}/{slug(q.model)}/{q.years[0]}/"
    return None


def caredge_url(q: CarQuery) -> str | None:
    pages = {"depreciation": "depreciation", "ownership_cost": "costs"}
    if q.make and q.model and q.effective_topic and (page := pages.get(q.effective_topic)):
        return f"https://caredge.com/{slug(q.make)}/{slug(q.model)}/{page}"
    return None
