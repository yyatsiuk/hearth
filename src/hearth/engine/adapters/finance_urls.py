"""Map Nasdaq quote and earnings pages, and the SEC's insider report, to the publisher's record.

Only the page forms below are records. Subpages (a quote's earnings or news tab), other
filters and the API addresses themselves keep their ordinary reading.
"""

from __future__ import annotations

import re
from datetime import date
from urllib.parse import urlencode

from hearth.engine.adapters.official_queries import Record

NASDAQ_API = "https://api.nasdaq.com/api/"
OWN_DISP = "https://www.sec.gov/cgi-bin/own-disp"
TICKERS = "https://www.sec.gov/files/company_tickers.json"
# Class shares appear as BRK.B on the quote page; anything else is not a listed symbol.
SYMBOL = r"[A-Za-z]{1,5}(?:\.[A-Za-z]{1,2})?"
_QUOTE = re.compile(r"/market-activity/(stocks|etf|funds-and-etfs)/(" + SYMBOL + ")", re.I)
# The parameters the report's own sort and paging links carry.
_OWN_PARAMS = {"action", "CIK", "type", "dateb", "owner", "start"}
_OWN_VALUES = {
    "type": r"(?:[345](?:/A)?)?",
    "dateb": r"(?:\d{8})?",
    "owner": r"(?:include|exclude|only)?",
    "start": r"\d{0,6}",
}


def quote_record(symbol: str, asset: str) -> Record:
    symbol = symbol.upper()
    return Record("nasdaq_quote", symbol, f"{NASDAQ_API}quote/{symbol}/info?assetclass={asset}")


def summary_url(record: Record) -> str:
    """The quote page requests both: last sale from `info`, valuation fields from `summary`."""
    return record.endpoint.replace("/info?", "/summary?", 1)


def nasdaq(_host: str, path: str, q: dict[str, str], _url: str) -> Record | None:
    if (m := _QUOTE.fullmatch(path)) and not q:
        return quote_record(m[2], "stocks" if m[1].lower() == "stocks" else "etf")
    if path.lower() != "/market-activity/earnings":
        return None
    if not q:
        # Without a date the publisher answers for its own current day.
        return Record("nasdaq_earnings", "", NASDAQ_API + "calendar/earnings")
    if q.keys() == {"date"} and re.fullmatch(r"\d{4}-\d{2}-\d{2}", q["date"]):
        try:
            day = date.fromisoformat(q["date"]).isoformat()
        except ValueError:
            return None
        return Record("nasdaq_earnings", day, f"{NASDAQ_API}calendar/earnings?date={day}")
    return None


def own_disp(path: str, q: dict[str, str]) -> Record | None:
    """The issuer's insider report, by CIK, or by ticker through the SEC's ticker record."""
    if path != "/cgi-bin/own-disp" or q.get("action") != "getissuer" or not q.keys() <= _OWN_PARAMS:
        return None
    if not all(re.fullmatch(_OWN_VALUES[k], v) for k, v in q.items() if k in _OWN_VALUES):
        return None
    cik = q.get("CIK", "")
    if re.fullmatch(r"0*[1-9]\d{0,9}", cik) and len(cik) <= 10:
        key = cik.zfill(10)
        query = urlencode([(k, key if k == "CIK" else v) for k, v in q.items()])
        return Record("sec_insiders", key, f"{OWN_DISP}?{query}")
    # The SEC's report refuses a ticker (HTTP 422, 2026-11-26); its ticker record resolves it.
    if q.keys() == {"action", "CIK"} and re.fullmatch(SYMBOL, cik):
        return Record("sec_insiders_ticker", cik.upper(), TICKERS)
    return None
