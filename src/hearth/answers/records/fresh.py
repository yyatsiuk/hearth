"""The publishers' own records for a plain question about a forecast, earthquakes or a rate.

docs/DESIGN.md section 10, Publisher records named by the question.
On 2026-11-26 `evidence` answered a place's
forecast with a zone forecast, an earthquake question with no USGS list, and read
aggregators for rates, while a hand-written address of the publisher's record answered in
one read. NWS records are read by `engine/adapters/official_urls.py`; USGS and ECB records
by `engine/adapters/public_records.py`.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlencode

from hearth.answers.records.places import Place, place, point, state, state_box, state_name
from hearth.answers.records.publisher_record import Record

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WHEN = re.compile(
    r"\b(?:today|tonight|tomorrow|(?:this|next)\s+week(?:end)?|weekend|"
    r"(?:next|coming)\s+\d{1,2}\s+days|" + "|".join(_DAYS) + r")\b",
    re.I,
)
_FORECAST = re.compile(r"\bforecast\b|\bweather\b", re.I)
# A sales, earnings or economic forecast is not the weather.
_NOT_WEATHER = re.compile(
    r"\b(?:earnings|revenue|sales|gdp|eps|inflation|economic|market|demand|budget|stock)\b", re.I
)
_QUAKE = re.compile(r"\b(?:earthquakes?|quakes?|temblors?|seismic events?)\b", re.I)
_MAGNITUDE = re.compile(
    r"\b(?:magnitude|mag\.?|m)\s*(\d(?:\.\d)?)\b"
    r"|\b(?:above|over|at least|greater than|larger than|stronger than)\s+(?:magnitude\s+)?"
    r"(\d(?:\.\d)?)\b",
    re.I,
)
_SPAN = re.compile(
    r"\b(?:last|past|previous)\s+(?:(?P<n>\d{1,3})\s+)?(?P<unit>hours?|days?|weeks?|months?)\b"
    r"|\b(?P<today>today)\b",
    re.I,
)
_LISTING = re.compile(r"\b(?:recent|latest|any|how many|list|largest|strongest)\b", re.I)
_RADIUS = re.compile(r"\bwithin\s+(\d{1,4})\s*(km|kilometers|kilometres|mi|miles)\b", re.I)
_RATE = re.compile(
    r"\b(?:exchange|conversion|reference|fx|forex|currency)\s+rates?\b|\bconvert\b", re.I
)
# Two currency codes as a pair: "USD to EUR", "EUR/USD" (checked against the codes below).
_PAIR = re.compile(r"\b([A-Z]{3})\s*(?:to|/|in|vs\.?)\s*([A-Z]{3})\b")
# The currencies of the ECB's daily reference rates (each quoted per euro).
_CURRENCIES = {
    "new zealand dollars?": "NZD",
    "hong kong dollars?": "HKD",
    "singapore dollars?": "SGD",
    "australian dollars?": "AUD",
    "canadian dollars?": "CAD",
    "us dollars?|u\\.s\\. dollars?|american dollars?|dollars?": "USD",
    "euros?": "EUR",
    "japanese yen|yen": "JPY",
    "british pounds?|pounds? sterling|pounds?": "GBP",
    "swiss francs?": "CHF",
    "chinese yuan|yuan|renminbi": "CNY",
    "indian rupees?|rupees?": "INR",
    "mexican pesos?": "MXN",
    "korean won|south korean won": "KRW",
    "brazilian reais|brazilian real": "BRL",
    "swedish kronor|swedish krona": "SEK",
    "norwegian kroner|norwegian krone": "NOK",
    "danish kroner|danish krone": "DKK",
    "polish zloty|zloty": "PLN",
    "hungarian forint|forint": "HUF",
    "turkish lira": "TRY",
    "south african rand": "ZAR",
}
_CODES = frozenset(
    [
        "USD",
        "EUR",
        "JPY",
        "GBP",
        "CHF",
        "CNY",
        "CAD",
        "AUD",
        "NZD",
        "HKD",
        "SGD",
        "INR",
        "MXN",
        "KRW",
        "BRL",
        "SEK",
        "NOK",
        "DKK",
        "PLN",
        "HUF",
        "CZK",
        "RON",
        "ISK",
        "TRY",
        "ZAR",
        "IDR",
        "ILS",
        "MYR",
        "PHP",
        "THB",
    ]
)
_CURRENCY = re.compile(
    r"\b(?:(" + "|".join(_CURRENCIES) + r")|(" + "|".join(sorted(_CODES)) + r"))\b", re.I
)


def _coordinate(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def weather(question: str, today: date) -> tuple[Record, ...]:
    """The NWS point forecast for a US place or point named with a day."""
    if not _FORECAST.search(question) or _NOT_WEATHER.search(question):
        return ()
    when = _WHEN.findall(question)
    where = place(question) or point(question)
    if not when or where is None or not _in_us(where):
        return ()
    days = [_day_name(w, today) for w in dict.fromkeys(w.casefold() for w in when)]
    days = ["Saturday", "Sunday"] if any("Weekend" in d for d in days) else days
    url = f"https://api.weather.gov/points/{_coordinate(where.lat)},{_coordinate(where.lon)}"
    return (Record(url, f"NWS's own point forecast · {where.label} · {', '.join(days)}"),)


def _day_name(word: str, today: date) -> str:
    # The forecast names its periods by weekday ("Friday"), never "Tomorrow".
    if word == "tomorrow":
        return f"{today + timedelta(days=1):%A}"
    return word.title()


def _in_us(where: Place) -> bool:
    # The 50 states and territories the NWS forecasts lie in these bounds; anywhere else
    # the point lookup answers 404.
    return 13 <= where.lat <= 72 and (-180 <= where.lon <= -64 or 144 <= where.lon <= 146)


def quakes(question: str, today: date) -> tuple[Record, ...]:
    """The USGS event query for earthquakes near a US place or in a US state."""
    if not _QUAKE.search(question):
        return ()
    # Earthquakes that happened, not earthquake insurance or a drill: a magnitude, a time
    # span or a word asking for a list.
    if not (_MAGNITUDE.search(question) or _SPAN.search(question) or _LISTING.search(question)):
        return ()
    magnitude = next((g for m in _MAGNITUDE.finditer(question) for g in m.groups() if g), "2.5")
    days = _days(question)
    start = today - timedelta(days=days)
    query: dict[str, str] = {"format": "geojson", "starttime": start.isoformat()}
    query["minmagnitude"] = magnitude
    if where := place(question):
        km = _km(question)
        query |= {"latitude": f"{where.lat}", "longitude": f"{where.lon}", "maxradiuskm": km}
        region = f"within {km} km of {where.label}"
    elif (code := state(question)) and (box := state_box(code)):
        names = ("minlatitude", "maxlatitude", "minlongitude", "maxlongitude")
        query |= {name: f"{value}" for name, value in zip(names, box, strict=True)}
        region = f"{state_name(code)} (a box around its places)"
    else:
        return ()
    query |= {"orderby": "time", "limit": "50"}
    return (
        Record(
            "https://earthquake.usgs.gov/fdsnws/event/1/query?" + urlencode(query),
            f"USGS's own earthquake list · M{magnitude}+ · {region} · since {start}",
        ),
    )


def _days(question: str) -> int:
    match = _SPAN.search(question)
    if match is None:
        return 7
    if match["today"]:
        return 1
    unit = match["unit"].casefold().rstrip("s")
    count = int(match["n"] or 1)
    days = {"hour": max(1, round(count / 24)), "day": count, "week": count * 7}.get(unit)
    return min(days if days is not None else count * 30, 365)


def _km(question: str) -> str:
    if match := _RADIUS.search(question):
        value = int(match[1])
        return str(round(value * 1.609) if match[2].casefold().startswith("mi") else value)
    return "100"


def rates(question: str, _today: date) -> tuple[Record, ...]:
    """The ECB's euro reference rates for the currencies a rate question names (two to four,
    the euro among them or not), each quoted per euro: "US dollar to euro and US dollar to
    Japanese yen" reads the USD and JPY series in one record (fresh-facts run, 2026-11-26)."""
    pairs = (m for m in _PAIR.finditer(question) if {m[1], m[2]} <= _CODES)
    if not _RATE.search(question) and next(pairs, None) is None:
        return ()
    found: list[str] = []
    for match in _CURRENCY.finditer(question):
        code = match[2].upper() if match[2] else _named(match[1])
        if match[2] and match[2] != match[2].upper():
            continue  # "try" or "won" written as words
        if code not in found:
            found.append(code)
    others = [code for code in found if code != "EUR"]
    if not 2 <= len(found) <= 4 or not others:
        return ()
    series = "+".join(others)
    url = (
        f"https://data-api.ecb.europa.eu/service/data/EXR/D.{series}.EUR.SP00.A?"
        "lastNObservations=2&format=jsondata"
    )
    pair = " and ".join(f"{code} per euro" for code in others)
    return (
        Record(
            url, f"ECB's own euro reference rate · {pair} (a daily reference rate, not a quote)"
        ),
    )


def _named(name: str) -> str:
    text = name.casefold()
    return next(code for pattern, code in _CURRENCIES.items() if re.fullmatch(pattern, text))
