"""The publishing bodies' own records for a fresh US figure: CPI and jobs, the Fed's range and
calendar, Freddie Mac's mortgage rate, a league's scoreboard and AAA.

docs/DESIGN.md section 10, Publisher records named by the question. On 2026-11-26 nine of
twelve fresh-fact tasks needed one to four extra reads because `evidence` led with mirrors
and ranking pages (fresh-facts run, top improvement 1). BLS releases are read by
`engine/adapters/official_releases.py`; the others by `engine/adapters/public_now.py`, except
AAA's state pages, read as pages. AirNow's city page is an application: the evidence reader
takes its plain-HTTP shell, which lacks the reading, so no AirNow record is named.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlencode

from hearth.answers.records.places import places, states
from hearth.answers.records.publisher_record import Record

BLS = "https://www.bls.gov/news.release/"
FED = "https://www.federalreserve.gov/monetarypolicy/"
_US = r"\b(?:US|U\.S\.|United States|national|nationwide|BLS|Bureau of Labor Statistics)\b"
_ABROAD = re.compile(
    r"\b(?:UK|British|euro ?area|eurozone|Canada|Canadian|Japan|China|Mexico|Germany|India|"
    r"Australia|state|county|city|metro)\b",
    re.I,
)
_CPI = re.compile(r"\bCPI(?:-U)?\b|\bconsumer price index\b|\binflation(?: rate)?\b", re.I)
_LATEST = re.compile(
    r"\b(?:latest|current|most recent|newest|this month|12-month|year[- ]over[- ]year|annual"
    r"|release)\b",
    re.I,
)
_JOBS = re.compile(
    r"\bunemployment rate\b|\bjobs report\b|\bemployment situation\b|\bnonfarm payrolls?\b", re.I
)
_RANGE = re.compile(
    r"\b(?:current|latest|present|today'?s?|now)\b[^?.]{0,40}\b(?:federal|fed) funds\b"
    r"[^?.]{0,20}\b(?:target(?: range)?|range|rate)\b"
    r"|\b(?:federal|fed) funds target range\b[^?.]{0,30}\b(?:current|now|today)\b",
    re.I,
)
_NEXT_FOMC = re.compile(
    r"\bnext\s+(?:FOMC|Fed(?:eral Reserve)?|rate[- ]setting)\s+(?:policy\s+)?meeting\b"
    r"|\bFOMC\s+(?:meeting\s+)?(?:calendar|schedule|dates)\b",
    re.I,
)
_MORTGAGE = re.compile(r"\b(?:30|15)-year(?: fixed)?(?:-rate)? mortgage(?: rate)?\b", re.I)
_MORTGAGE_ASK = re.compile(r"\bFreddie Mac\b|\bPMMS\b|\bweekly\b|\baverage\b|\bcurrent\b", re.I)
_OTHER_RATES = re.compile(r"\b(?:Bankrate|Zillow|Mortgage News Daily|MBA)\b", re.I)
_LEAGUES = {
    r"NFL": "football/nfl",
    r"NBA": "basketball/nba",
    r"WNBA": "basketball/wnba",
    r"MLB": "baseball/mlb",
    r"NHL": "hockey/nhl",
    r"MLS": "soccer/usa.1",
    r"college football|NCAA football": "football/college-football",
    r"college basketball|NCAA (?:men's )?basketball": "basketball/mens-college-basketball",
}
_SCORES = re.compile(
    r"\b(?:scores?|games?|results?|who won|final score|scoreboard|matchups?)\b", re.I
)
_WHEN = re.compile(r"\b(?:today|tonight|last night|yesterday|this week|thanksgiving)\b", re.I)
_GAS = re.compile(r"\b(?:gas|gasoline|diesel|fuel)\b", re.I)
# A price asked, by AAA or as an average: "AAA average price regular gasoline today California
# versus Nevada" named no record while only "gas prices" counted (fresh re-run, W5).
_GAS_ASK = re.compile(r"\bAAA\b|\baverages?\b|\bprices?\b|\bcheaper\b", re.I)
_OTHER_GAS = re.compile(
    r"\bGasBuddy\b|\bEIA\b|\bcity list\b|\bnatural gas\b|\bHenry Hub\b|\bjet fuel\b", re.I
)


def bls(question: str, _today: date) -> tuple[Record, ...]:
    """BLS's latest CPI or Employment Situation release for a national US figure."""
    if not re.search(_US, question, re.I) or _ABROAD.search(question):
        return ()
    if re.search(r"\bPCE\b|personal consumption", question, re.I):
        return ()  # a BEA measure, not BLS's
    if _CPI.search(question) and _LATEST.search(question):
        return (Record(BLS + "cpi.nr0.htm", "BLS's own latest CPI release · all items CPI-U"),)
    if _JOBS.search(question):
        return (Record(BLS + "empsit.nr0.htm", "BLS's own latest Employment Situation release"),)
    return ()


def fed(question: str, _today: date) -> tuple[Record, ...]:
    """The Fed's own target-range table and meeting calendar; not the New York Fed's effective
    rate, nor what a statement said."""
    if re.search(r"\beffective (?:federal|fed) funds\b|\bEFFR\b", question, re.I):
        return ()
    out = []
    if _RANGE.search(question):
        out.append(
            Record(FED + "openmarket.htm", "Federal Reserve's own target range table · fed funds")
        )
    if _NEXT_FOMC.search(question):
        out.append(Record(FED + "fomccalendars.htm", "Federal Reserve's own FOMC calendar"))
    return tuple(out)


def mortgage(question: str, _today: date) -> tuple[Record, ...]:
    """Freddie Mac's weekly survey for a 30- or 15-year fixed rate it publishes."""
    if not _MORTGAGE.search(question) or not _MORTGAGE_ASK.search(question):
        return ()
    if _OTHER_RATES.search(question) and not re.search(r"\bFreddie Mac\b", question, re.I):
        return ()
    url = "https://www.freddiemac.com/pmms/docs/PMMS_history.csv"
    return (Record(url, "Freddie Mac's own weekly mortgage survey (PMMS) · 30- and 15-year"),)


def scores(question: str, today: date) -> tuple[Record, ...]:
    """A league's scoreboard for the asked day, from its public JSON record."""
    if not _SCORES.search(question) or not (when := _WHEN.search(question)):
        return ()
    league = next(
        (path for name, path in _LEAGUES.items() if re.search(rf"\b(?:{name})\b", question, re.I)),
        None,
    )
    if league is None:
        return ()
    day = today - timedelta(days=1) if when[0].casefold() in {"last night", "yesterday"} else today
    url = f"https://site.api.espn.com/apis/site/v2/sports/{league}/scoreboard?" + urlencode(
        {"dates": f"{day:%Y%m%d}"}
    )
    return (Record(url, f"ESPN's own scoreboard · {league.rsplit('/', 1)[-1]} · {day}"),)


def gas(question: str, _today: date) -> tuple[Record, ...]:
    """AAA's own state page for each state asked: the state average with its date, metros."""
    if not _GAS.search(question) or not _GAS_ASK.search(question) or _OTHER_GAS.search(question):
        return ()
    codes = list(states(question)) or [p.label[-2:] for p in places(question)]
    return tuple(
        Record(
            f"https://gasprices.aaa.com/?state={code}",
            f"AAA's own state gas price averages · {code}",
        )
        for code in dict.fromkeys(codes)
    )[:3]
