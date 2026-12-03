"""Bind VIN history to daemon search and public-only reads."""

from decimal import Decimal

from hearth.daemon.offer_reads import PublicReads
from hearth.daemon.tool_support import ToolCall
from hearth.models import Document, SearchOptions, SearchResponse
from hearth.offers.cars.contracts import Report
from hearth.offers.cars.history.display import HistoryReport
from hearth.offers.cars.history.flags import ExpectedPrice, market_price_flags
from hearth.offers.cars.history.recalls import recall_reader, recall_url
from hearth.offers.cars.history.web import HistoryWeb, public_reader


def history_web(call: ToolCall, pool: PublicReads) -> HistoryWeb:
    engine = call.reads.service.engine

    async def search(query: str, options: SearchOptions) -> SearchResponse:
        return await call.reads.service.search.search(query, options, fresh=True)

    public_recall = recall_reader(engine)

    async def recall(vin: str) -> Document:
        return await pool.fetch(
            recall_url(vin), "nhtsa.gov", "nhtsa.gov", lambda: public_recall(vin)
        )

    return HistoryWeb(search, pool.wrap_url(public_reader(engine)), recall)


def add_market_flags(history: Report, price: Report) -> Report:
    if not isinstance(history, HistoryReport):
        return history
    estimate = next(
        (c for row in price.rows for c in row.claims if c.field == "market_expected_usd"), None
    )
    if estimate is None or not isinstance(estimate.value, Decimal) or estimate.value <= 0:
        return history
    flags = market_price_flags(
        history.timeline, ExpectedPrice(usd=estimate.value, refs=estimate.refs)
    )
    return history.model_copy(
        update={
            "timeline_notes": tuple(
                sorted((*history.timeline_notes, *flags), key=lambda n: -n.priority)
            )
        }
    )
