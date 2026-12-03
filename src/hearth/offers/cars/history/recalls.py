"""Read the result rendered by the official public VIN deep link."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from datetime import date as Day
from urllib.parse import urldefrag

import httpx

from hearth.connected_browser.after_check import AfterCheck
from hearth.connected_browser.fallback import CheckBrowser
from hearth.engine.detect.checks import PASSABLE_KINDS
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.models import Document, Frozen, ScrapeOptions
from hearth.offers.cars.contracts import Ref
from hearth.offers.cars.history.observations import _DATE, day_from, visible_lines
from hearth.offers.cars.marketplaces.cards import pieces
from hearth.offers.cars.source_reads import wall_status
from hearth.offers.cars.vin import normalize_vin
from hearth.ports import ScrapeEngine
from hearth.request_context import original_public, request_scope

type RecallReader = Callable[[str], Awaitable[Document]]

_COUNT = r"\b([0-9]{1,2}) unrepaired recalls? associated with this VIN\b"
_RESULT = re.compile(_COUNT, re.I)
_VIN_LABEL = re.compile(r"\bVIN\s*:\s*([A-HJ-NPR-Z0-9]{17})\b", re.I)
_NHTSA = re.compile(r"\bNHTSA Recall Number\s*:?\s*(\d{2}V\d{3}(?:\d{3})?)\b", re.I)
_MAKER = re.compile(r"\bManufacturer Recall Number\s*:?\s*([A-Z0-9][A-Z0-9-]{0,24})\b", re.I)
_STATUS = re.compile(
    r"\bRecall Status\s*:?\s*(Recall (?:Incomplete|Complete)|"
    r"Remedy Not Yet Available|Remedy Available|Incomplete|Complete)\b",
    re.I,
)
_DATE_TOKEN = re.compile(rf"(?:recall date\s*:?\s*)?({_DATE})", re.I)
_SUMMARY = re.compile(
    r"(?:^|\n)Summary\s*:?\s*(.+?)(?=\n(?:Safety Risk|Consequence|Remedy|"
    r"Manufacturer Recall Number|Recall Status|Notes|More about recalls|"
    r"Report a Safety Problem)\b|\Z)",
    re.I | re.S,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")
_OPTIONS = ScrapeOptions(
    mode="full",
    fresh=True,
    fallback=False,
    browser_recovery=False,
    browser_http=False,
    timeout_s=13,
)


class Recall(Frozen):
    date: Day | None = None
    manufacturer_number: str | None = None
    nhtsa_number: str
    status: str | None = None
    summary: str | None = None


class RecallLookup(Frozen):
    ref: Ref
    open_count: int | None = None
    recalls: tuple[Recall, ...] = ()
    status: str


def recall_url(vin: str) -> str:
    if normalize_vin(vin) != vin:
        raise ValueError("Use a normalized VIN")
    return f"https://www.nhtsa.gov/recalls?vymm={vin}"


def recall_reader(engine: ScrapeEngine, connected: CheckBrowser | None = None) -> RecallReader:
    async def read(vin: str) -> Document:
        url = recall_url(vin)
        with request_scope("scrape"), original_public(lambda other: other == url):
            public = await engine.scrape(url, _OPTIONS)
        if not connected or public.final_url != url:
            return public
        shell = _incomplete(public, vin)
        if shell is None:
            return public
        outcome = await AfterCheck(connected, requested_url=url)(
            url, _OPTIONS, shell, asyncio.get_running_loop().time() + 18
        )
        return outcome.document if outcome and outcome.document is not None else public

    return read


def _incomplete(public: Document, vin: str) -> Document | None:
    if public.status == "blocked" and public.block and public.block.kind in PASSABLE_KINDS:
        return public
    if not public.ok or wall_status(public) or _result(public, vin):
        return None
    # Feed only this exact official lookup to the existing protected-site and quota checks.
    warnings = (*public.diagnostics.warnings, INCOMPLETE + "official VIN lookup")
    return public.model_copy(
        update={
            "diagnostics": public.diagnostics.model_copy(update={"warnings": warnings}),
        }
    )


def _recall_details(result: tuple[str, ...]) -> tuple[Recall, ...]:
    # Records begin with a publication date. Bind field labels to that record, not the next one.
    starts = [
        (i, day_from(m[1])) for i, line in enumerate(result) if (m := _DATE_TOKEN.fullmatch(line))
    ]
    records = tuple(
        (day, "\n".join(result[start + 1 : end]))
        for (start, day), (end, _) in zip(starts, (*starts[1:], (len(result), None)), strict=False)
    ) or ((None, "\n".join(result)),)
    recalls = {}
    for day, record in records:
        if not (campaign := _NHTSA.search(record)):
            continue
        maker = _MAKER.search(record)
        status = _STATUS.search(record)
        summary = _SUMMARY.search(record)
        number = campaign[1].upper()
        recalls[number] = Recall(
            date=day,
            manufacturer_number=maker[1] if maker else None,
            nhtsa_number=number,
            status=status[1] if status else None,
            summary=_SENTENCE_END.split(" ".join(summary[1].split()), maxsplit=1)[0]
            if summary
            else None,
        )
    return tuple(recalls.values())


async def exact_recalls(read: RecallReader, vin: str) -> RecallLookup:
    url = recall_url(vin)
    try:
        doc = await read(vin)
    except (OSError, ValueError, TimeoutError, httpx.HTTPError):
        return RecallLookup(
            ref=Ref(source="nhtsa", url=url, read_at=datetime.now(UTC), locator="VIN lookup"),
            status="Public lookup failed",
        )
    ref = Ref(source="nhtsa", url=url, read_at=doc.fetched_at, locator="Official VIN lookup")
    code = f"HTTP {doc.http_status}" if doc.http_status is not None else "No HTTP status"
    if urldefrag(doc.final_url).url != url:
        return RecallLookup(ref=ref, status="Lookup finished at another address")
    if wall_status(doc) or not doc.ok:
        status = wall_status(doc) or (doc.block.kind if doc.block else doc.status)
        return RecallLookup(ref=ref, status=f"{code} · {status}")
    if result := _result(doc, vin):
        count, details = result
        return RecallLookup(
            ref=ref,
            open_count=count,
            status=code,
            recalls=_recall_details(details)[:count] if count else (),
        )
    return RecallLookup(ref=ref, status=f"{code} returned no matching result block")


def _result(doc: Document, vin: str) -> tuple[int, tuple[str, ...]] | None:
    data = tuple(value.strip() for line in visible_lines(doc.markdown) for value in pieces(line))
    for index, text in enumerate(data):
        reported = _RESULT.fullmatch(text.rstrip("."))
        if not reported:
            continue  # The FAQ quotes the same phrase as an example inside a sentence.
        # The VIN and optional data-refresh line are part of the publisher's result header.
        headers = tuple(_VIN_LABEL.finditer(" ".join(data[max(0, index - 5) : index])))
        if len(headers) != 1 or headers[0][1].upper() != vin:
            continue
        end = next(
            (
                j
                for j in range(index + 1, len(data))
                if _VIN_LABEL.search(data[j])
                or _RESULT.fullmatch(data[j])
                or data[j].casefold()
                in {"frequently asked questions", "recall faqs", "what is a recall?"}
            ),
            len(data),
        )
        return int(reported[1]), data[index + 1 : end]
    return None
