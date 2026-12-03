"""Nasdaq's quote and earnings-calendar records, as Nasdaq's own pages request them.

Values stay as the publisher writes them. A field the record lacks is left out and named,
never computed from other fields.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from hearth.engine.adapters.official_queries import Record, Summary
from hearth.engine.direct.client import RawResource

_BLANK = {"", "N/A", "NA", "--"}
# The record's own labels, grouped onto lines; any other non-blank entry follows these.
_GROUPS = (
    ("PreviousClose",),
    ("MarketCap",),
    ("PERatio", "ForwardPE1Yr", "EarningsPerShare"),
    ("AnnualizedDividend", "Yield", "ExDividendDate", "DividendPaymentDate"),
    ("SpecialDividendAmount", "SpecialDividendDate", "SpecialDividendPaymentDate"),
    ("FiftTwoWeekHighLow", "TodayHighLow"),
    ("ShareVolume", "AverageVolume", "FiftyDayAvgDailyVol"),
    ("Exchange", "Sector", "Industry"),
    ("OneYrTarget",),
)
# Named in the reply when the summary record does not carry them (brief: do not compute).
_EXPECTED = {
    "MarketCap": "market cap",
    "PERatio": "P/E ratio",
    "ForwardPE1Yr": "forward P/E",
    "EarningsPerShare": "EPS",
    "AnnualizedDividend": "dividend",
    "Yield": "yield",
    "FiftTwoWeekHighLow": "52-week range",
}
_TIMES = {
    "time-pre-market": "before open",
    "time-after-hours": "after close",
    "time-not-supplied": "not supplied",
}
# Calendar columns in reading order; reported EPS and surprise appear only for past days.
_COLUMNS = (
    ("time", "Time"),
    ("symbol", "Symbol"),
    ("name", "Company"),
    ("marketCap", "Market cap"),
    ("fiscalQuarterEnding", "Fiscal quarter"),
    ("epsForecast", "Consensus EPS forecast"),
    ("noOfEsts", "Estimates"),
    ("eps", "Reported EPS"),
    ("surprise", "% surprise"),
    ("lastYearEPS", "Last year's EPS"),
)
# Selection allows 4,950 characters of fields (official_output.render); keep the table inside.
_FIELDS_BUDGET = 4800


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class _Status(_Model):
    rCode: int


class _Labelled(_Model):
    label: str
    value: str | None = None


class _Sale(_Model):
    lastSalePrice: str
    netChange: str | None = None
    percentageChange: str | None = None
    lastTradeTimestamp: str
    isRealTime: bool | None = None


class _Event(_Model):
    eventName: str | None = None
    message: str | None = None


class _Notice(_Model):
    eventTypes: tuple[_Event, ...] = ()


class _Info(_Model):
    symbol: str
    companyName: str
    primaryData: _Sale
    secondaryData: _Sale | None = None
    marketStatus: str | None = None
    notifications: tuple[_Notice, ...] | None = None


class _QuoteSummary(_Model):
    symbol: str
    summaryData: dict[str, _Labelled]


class _Row(_Model):
    symbol: str
    name: str
    time: str | None = None
    marketCap: str | None = None
    fiscalQuarterEnding: str | None = None
    epsForecast: str | None = None
    noOfEsts: str | None = None
    eps: str | None = None
    surprise: str | None = None
    lastYearEPS: str | None = None


class _Calendar(_Model):
    asOf: str
    headers: dict[str, str]
    rows: tuple[_Row, ...] | None = None


class _Envelope[T: _Model](_Model):
    data: T | None = None
    status: _Status


def _data[T: _Model](body: bytes, model: type[T]) -> T:
    # An unknown symbol answers 200 with `data: null` and a non-200 rCode.
    envelope = _Envelope[model].model_validate_json(body)  # type: ignore[valid-type]
    if envelope.status.rCode != 200 or envelope.data is None:
        raise ValueError("Nasdaq returned no record for this address")
    return envelope.data


def _shown(value: str | None) -> bool:
    return value is not None and value.strip() not in _BLANK


def _sale(sale: _Sale) -> str:
    change = sale.netChange if _shown(sale.netChange) else ""
    if _shown(sale.percentageChange):
        change = f"{change} ({sale.percentageChange})" if change else f"{sale.percentageChange}"
    return f"{sale.lastSalePrice}" + (f" · change {change}" if change else "")


def _summary_lines(entries: dict[str, _Labelled]) -> tuple[list[str], list[str]]:
    present = {k: v for k, v in entries.items() if _shown(v.value)}
    grouped = [key for group in _GROUPS for key in group]
    lines = []
    for group in (*_GROUPS, tuple(k for k in present if k not in grouped)):
        parts = [f"{present[k].label}: {present[k].value}" for k in group if k in present]
        if parts:
            lines.append(" · ".join(parts))
    missing = [name for key, name in _EXPECTED.items() if key not in present]
    return lines, missing


def quote(record: Record, info: RawResource, summary: RawResource | None) -> Summary:
    data = _data(info.body, _Info)
    if data.symbol.upper() != record.key:
        raise ValueError("Nasdaq returned a different symbol")
    sale = data.primaryData
    read = info.fetched_at.strftime("%Y-%m-%d %H:%M UTC")
    status = f"market {data.marketStatus.lower()}" if data.marketStatus else ""
    realtime = ""
    if sale.isRealTime is not None:
        realtime = "real-time" if sale.isRealTime else "not real-time"
    fields = [
        " · ".join(
            filter(None, (f"As of {sale.lastTradeTimestamp} (last trade)", status, realtime))
        )
        + f" · read {read}",
        f"Last sale: {_sale(sale)}",
    ]
    if data.secondaryData and _shown(data.secondaryData.lastSalePrice):
        extra = data.secondaryData
        fields.append(f"Extended-hours sale: {_sale(extra)} · as of {extra.lastTradeTimestamp}")
    missing = list(_EXPECTED.values())
    labels = ["Last sale"]
    if summary is not None:
        values = _data(summary.body, _QuoteSummary)
        if values.symbol.upper() != record.key:
            raise ValueError("Nasdaq summary is for a different symbol")
        lines, missing = _summary_lines(values.summaryData)
        fields.extend(lines)
        labels.extend(line.split(":", 1)[0] for line in lines)
    else:
        fields.append("Nasdaq's summary record (market cap, valuation, dividend) was not read.")
    for notice in data.notifications or ():
        for event in notice.eventTypes:
            if event.eventName == "Earnings Date" and event.message:
                fields.append("Earnings date: " + event.message.split(":", 1)[-1].strip())
                labels.append("Earnings date")
    if missing and summary is not None:
        fields.append("Not in Nasdaq's summary record: " + ", ".join(missing) + ".")
    title = f"{data.companyName} ({record.key}) · Nasdaq quote"
    return Summary(title, tuple(fields), tuple(labels))


def _cap(row: _Row) -> int:
    digits = (row.marketCap or "").removeprefix("$").replace(",", "")
    return int(digits) if digits.isdecimal() else -1


def _cell(row: _Row, key: str) -> str:
    value = getattr(row, key) or ""
    value = _TIMES.get(value, value) if key == "time" else value
    return " ".join(value.replace("|", "/").split()) or "—"


def _table(rows: list[_Row], columns: list[tuple[str, str]], budget: int) -> tuple[str, int]:
    lines = [
        "| " + " | ".join(label for _, label in columns) + " |",
        "|" + "---|" * len(columns),
    ]
    size = sum(len(line) + 1 for line in lines)
    shown = 0
    for row in rows:
        line = "| " + " | ".join(_cell(row, key) for key, _ in columns) + " |"
        if size + len(line) + 1 > budget:
            break
        lines.append(line)
        size += len(line) + 1
        shown += 1
    return "\n".join(lines), shown


def calendar(record: Record, body: bytes) -> Summary:
    data = _data(body, _Calendar)
    day = datetime.strptime(data.asOf.strip(), "%a, %b %d, %Y").date()
    if record.key and day.isoformat() != record.key:
        raise ValueError("Nasdaq calendar is for a different date")
    # Largest first; a row without a market cap goes last, publisher order otherwise kept.
    rows = sorted(data.rows or (), key=lambda row: -_cap(row))
    title = f"Nasdaq earnings calendar for {data.asOf.strip()}"
    head = (
        f"Nasdaq earnings calendar · record date {day.isoformat()} ({data.asOf.strip()}) "
        f"· {len(rows)} companies · sorted by market cap, largest first"
    )
    if not rows:
        return Summary(title, (head, "Nasdaq lists no earnings reports for this date."), ())
    columns = [(key, label) for key, label in _COLUMNS if key in data.headers]
    note = "Time is as Nasdaq lists it: before open, after close or not supplied."
    if all(row.time == "time-not-supplied" for row in rows):
        # Past days carry no times; the column would repeat one value on every row.
        columns = [column for column in columns if column[0] != "time"]
        note = "Nasdaq supplies no report times for this date."
    room = _FIELDS_BUDGET - len(head) - len(note) - 200
    table, shown = _table(rows, columns, room)
    fields = [head, note, table]
    if shown < len(rows):
        fields.append(
            f"Showing the {shown} largest of {len(rows)} companies; {len(rows) - shown} with "
            "smaller market caps are left out. The publisher data link below has every row."
        )
    return Summary(title, tuple(fields), tuple(label for _, label in columns))
