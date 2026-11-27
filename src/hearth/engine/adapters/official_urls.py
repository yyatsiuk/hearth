"""Map a public record view to the same record at its publisher. Other views fall through."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from hearth.engine.adapters import (
    finance_urls,
    ownership,
    patents,
    public_records,
    research_urls,
)
from hearth.engine.adapters.official_queries import Record, company_query, studies

__all__ = ["Record", "target", "vehicle_record"]

UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
CPSC = "https://www.saferproducts.gov/RestWebServices/Recall?"
NHTSA = "https://api.nhtsa.gov/recalls/recallsByVehicle?"
SEC = "https://data.sec.gov/"
NWS = "https://api.weather.gov"
REGISTER = "https://www.federalregister.gov"


def _weather(path: str, q: dict[str, str]) -> Record | None:
    if path != "/MapClick.php":
        return None
    if set(q) == {"lat", "lon"}:
        lat, lon = q["lat"], q["lon"]
    elif {"textField1", "textField2"} <= q.keys() <= {
        "textField1",
        "textField2",
        "site",
        "state",
        "CityName",
        "e",
    } and q.get("e", "0") == "0":
        lat, lon = q["textField1"], q["textField2"]
    else:
        return None
    if not all(re.fullmatch(r"-?\d{1,3}(?:\.\d{1,12})?", n) for n in (lat, lon)):
        return None
    if abs(float(lat)) > 90 or abs(float(lon)) > 180:
        return None
    key = ",".join(f"{float(n):.4f}".rstrip("0").rstrip(".") for n in (lat, lon))
    return Record("forecast", key, f"{NWS}/points/{key}")


def vehicle_record(year: str, make: str, model: str) -> Record | None:
    if re.fullmatch(r"(?:19|20)\d\d", year) and all(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 +.-]{0,49}", v) for v in (make, model)
    ):
        query = urlencode({"make": make, "model": model, "modelYear": year})
        return Record("vehicle", f"{year} {make} {model}".upper(), NHTSA + query)
    return None


def _pubmed(key: str) -> Record:
    return Record(
        "pubmed",
        key,
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id="
        + key
        + "&retmode=xml&tool=hearth",
    )


def _label(key: str) -> Record:
    key = key.lower()
    return Record("label", key, f"https://dailymed.nlm.nih.gov/dailymed/services/v2/spls/{key}.xml")


def _road(host: str, path: str, q: dict[str, str], _url: str) -> Record | None:
    if host != "api.nhtsa.gov" and path == "/recalls" and q.keys() == {"vymm"}:
        value = " ".join(q["vymm"].split())
        if re.fullmatch(r"(?:19|20)\d\d [A-Za-z0-9][A-Za-z0-9 +.-]{1,100}", value):
            year = value.split(" ", 1)[0]
            return Record(
                "vehicle_search",
                value.upper(),
                "https://api.nhtsa.gov/products/vehicle/makes?"
                + urlencode({"modelYear": year, "issueType": "r"}),
            )
    key = "campaignNumber" if host == "api.nhtsa.gov" else "nhtsaId"
    route = "/recalls/campaignNumber" if host == "api.nhtsa.gov" else "/recalls"
    if path == route and set(q) == {key} and re.fullmatch(r"\d{2}[A-Z]\d{6}", q[key], re.I):
        campaign = q[key].upper()
        return Record(
            "campaign",
            campaign,
            "https://api.nhtsa.gov/recalls/campaignNumber?campaignNumber=" + campaign,
        )
    if (
        host == "api.nhtsa.gov"
        and path == "/recalls/recallsByVehicle"
        and set(q) == {"modelYear", "make", "model"}
    ):
        return vehicle_record(q["modelYear"], q["make"], q["model"])
    return None


def _products(host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    if host == "www.cpsc.gov" and not q and re.fullmatch(r"/recall-products/[\w-]+", path):
        return Record("category", path.rsplit("/", 1)[1], url)
    if (
        host == "www.saferproducts.gov"
        and path == "/RestWebServices/Recall"
        and q.get("format", "").lower() == "json"
    ):
        if (
            q.get("ProductName", "").strip()
            and len(q["ProductName"]) <= 100
            and q.keys() <= {"format", "ProductName", "RecallDateStart", "RecallDateEnd"}
            and all(
                re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
                for k, date in q.items()
                if k.startswith("RecallDate")
            )
        ):
            return Record("products", q["ProductName"], url)
        if q.keys() == {"format", "RecallNumber"} and re.fullmatch(r"\d{5,6}", q["RecallNumber"]):
            return Record("product_number", q["RecallNumber"], url)
        if q.keys() == {"format", "RecallURL"} and re.fullmatch(
            r"https://www\.cpsc\.gov/Recalls/\d{4}/[\w%-]{1,420}", q["RecallURL"], re.I
        ):
            return Record(
                "product",
                q["RecallURL"],
                CPSC + urlencode({"format": "json", "RecallURL": q["RecallURL"]}),
            )
    if (
        host == "www.cpsc.gov"
        and not q
        and re.fullmatch(r"/Recalls/\d{4}/[\w%-]{1,420}", path, re.I)
    ):
        return Record("product", url, CPSC + urlencode({"format": "json", "RecallURL": url}))
    return None


def _nws(host: str, path: str, q: dict[str, str], url: str) -> Record | None:  # noqa: PLR0911
    if host == "api.weather.gov" and not q:
        if m := re.fullmatch(r"/zones/forecast/([A-Z]{2}Z\d{3})/forecast", path):
            return Record("zone", m[1], url)
        if m := re.fullmatch(r"/gridpoints/([A-Z]{3}/\d+,\d+)/forecast", path):
            return Record("grid", m[1], url)
        if m := re.fullmatch(r"/points/(-?[\d.]+),(-?[\d.]+)", path):
            return _weather("/MapClick.php", {"lat": m[1], "lon": m[2]})
    if (
        host == "beta.weather.gov"
        and not q
        and (m := re.fullmatch(r"/forecast/state/([A-Z]{2})/alerts", path))
    ):
        return Record("alerts", m[1], NWS + "/alerts/active?area=" + m[1])
    if (
        host == "www.weather.gov"
        and path == "/wwamap/wwatxtget.php"
        and set(q) == {"cwa", "wwa"}
        and q["cwa"].lower() == "usa"
        and re.fullmatch(r"[A-Za-z ]{3,65}", q["wwa"])
    ):
        event = q["wwa"].title()
        return Record("alerts", event, NWS + "/alerts/active?" + urlencode({"event": event}))
    if host == "forecast.weather.gov":
        if (
            path == "/MapClick.php"
            and q.keys() == {"zoneid"}
            and re.fullmatch(r"[A-Z]{2}Z\d{3}", q["zoneid"])
        ):
            zone = q["zoneid"]
            return Record("zone", zone, f"{NWS}/zones/forecast/{zone}/forecast")
        return _weather(path, q)
    if (
        host == "api.weather.gov"
        and path == "/alerts/active"
        and set(q) == {"event"}
        and re.fullmatch(r"[A-Za-z ]{3,65}", q["event"])
    ):
        return Record("alerts", q["event"], url)
    if (
        host == "api.weather.gov"
        and path == "/alerts/active"
        and set(q) == {"area"}
        and re.fullmatch("[A-Z]{2}", q["area"])
    ):
        return Record("alerts", q["area"], url)
    return None


def _medical(host: str, path: str, q: dict[str, str], url: str) -> Record | None:  # noqa: PLR0911
    if host == "eutils.ncbi.nlm.nih.gov" and (search := public_records.pubmed_search(path, q, url)):
        return search
    if host == "clinicaltrials.gov" and (endpoint := studies(path, q)):
        return Record("studies", "", endpoint)
    if (
        host == "clinicaltrials.gov"
        and not q
        and (m := re.fullmatch(r"/(?:study|ct2/show|api/v2/studies)/(NCT\d{8})", path))
    ):
        return Record("trial", m[1], f"https://clinicaltrials.gov/api/v2/studies/{m[1]}")
    if (
        host == "eutils.ncbi.nlm.nih.gov"
        and path == "/entrez/eutils/efetch.fcgi"
        and q.get("db") == "pubmed"
        and q.get("retmode", "xml") == "xml"
        and q.keys() <= {"db", "id", "retmode", "tool"}
        and re.fullmatch(r"[1-9]\d{0,8}", q.get("id", ""))
    ):
        return _pubmed(q["id"])
    if (
        host == "dailymed.nlm.nih.gov"
        and not q
        and (m := re.fullmatch(r"/dailymed/services/v2/spls/(" + UUID + r")\.xml", path))
    ):
        return _label(m[1])
    if (
        host == "pubmed.ncbi.nlm.nih.gov"
        and not q
        and (m := re.fullmatch(r"/([1-9]\d{0,8})", path))
    ):
        return _pubmed(m[1])
    if (
        host in {"dailymed.nlm.nih.gov", "www.dailymed.nlm.nih.gov"}
        and path
        in {"/dailymed/drugInfo.cfm", "/dailymed/lookup.cfm", "/dailymed/fda/fdaDrugXsl.cfm"}
        and (
            set(q) == {"setid"}
            or (
                path == "/dailymed/lookup.cfm"
                and set(q) == {"setid", "version"}
                and bool(re.fullmatch(r"[1-9]\d{0,4}", q["version"]))
            )
        )
        and re.fullmatch(UUID, q["setid"])
    ):
        return _label(q["setid"])
    return None


def _sec(host: str, path: str, q: dict[str, str], url: str) -> Record | None:  # noqa: PLR0911
    if host == "www.sec.gov" and (insiders := finance_urls.own_disp(path, q)):
        return insiders
    if (
        host == "www.sec.gov"
        and not q
        and (
            m := re.fullmatch(
                r"/Archives/edgar/data/(\d{1,10})/(?:(\d{18})/)?(\d{10}-\d{2}-\d{6})-index\.html?",
                path,
            )
        )
        and (m[2] is None or m[2] == m[3].replace("-", ""))
    ):
        key = m[1].zfill(10)
        return Record("filing_index", key, f"{SEC}api/xbrl/companyfacts/CIK{key}.json")
    if host == "www.sec.gov" and not q and (filing := ownership.direct_record(path)):
        return filing
    if host == "www.sec.gov" and (record := ownership.search(path, q)):
        return record
    if host == "www.sec.gov" and (name := company_query(path, q)):
        if re.fullmatch(r"\d{1,10}", name):
            key = name.zfill(10)
            return Record("sec", key, f"{SEC}submissions/CIK{key}.json")
        return Record("issuer", name, "https://www.sec.gov/files/company_tickers.json")
    if (
        host == "data.sec.gov"
        and not q
        and (m := re.fullmatch(r"/submissions/CIK(\d{10})\.json", path))
    ):
        return Record("sec", m[1], url)
    if (
        host == "data.sec.gov"
        and not q
        and (m := re.fullmatch(r"/api/xbrl/companyfacts/CIK(\d{10})\.json", path))
    ):
        return Record("facts", m[1], url)
    return None


def _bls(host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    if host == "www.bls.gov" and path == "/cpi/news.htm" and not q:
        return Record(
            "release", "/news.release/cpi.nr0.htm", "https://www.bls.gov/news.release/cpi.nr0.htm"
        )
    if (
        (
            (host in {"data.bls.gov", "www.bls.gov"} and path.startswith("/timeseries/"))
            or (host == "api.bls.gov" and path.startswith("/publicAPI/v1/timeseries/data/"))
        )
        and not q
        and (
            m := re.fullmatch(
                r"/(?:publicAPI/v1/timeseries/data|timeseries)/([A-Z][A-Z0-9]{3,24})", path
            )
        )
    ):
        return Record("bls", m[1], "https://api.bls.gov/publicAPI/v1/timeseries/data/" + m[1])
    if (
        host == "www.bls.gov"
        and not q
        and (
            path
            in {
                "/news.release/cpi.nr0.htm",
                "/news.release/empsit.nr0.htm",
                "/news.release/cpi.t01.htm",
                "/news.release/cpi.t05.htm",
                "/cpi/latest-numbers.htm",
            }
            or re.fullmatch(r"/news.release/archives/(?:cpi|empsit)_\d{8}\.htm", path)
        )
    ):
        return Record("release", path, url)
    return None


def _treasury(_host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    if url.startswith(TREASURY + "TextView?") or url.startswith(TREASURY + "pages/xml?"):
        selector = "data" if path.endswith("/xml") else "type"
        field = (
            "field_tdr_date_value_month"
            if "field_tdr_date_value_month" in q
            else "field_tdr_date_value"
        )
        month = q.get(field, "")
        pattern = r"(?:19|20)\d\d" + (r"(?:0[1-9]|1[0-2])" if field.endswith("_month") else "")
        if (
            q.keys() == {selector, field}
            and q[selector] == "daily_treasury_yield_curve"
            and re.fullmatch(pattern, month)
        ):
            return Record(
                "treasury",
                month,
                TREASURY + f"pages/xml?data=daily_treasury_yield_curve&{field}=" + month,
            )
    return None


def _register(host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    if path == "/api/v1/documents.json" and (search := public_records.register_search(q, url)):
        return search
    if (
        host == "www.federalregister.gov"
        and not q
        and (m := re.fullmatch(r"/api/v1/documents/(\d{4}-\d{4,6})\.json", path))
    ):
        return Record("register", m[1], url)
    if (
        host == "www.federalregister.gov"
        and not q
        and (
            m := re.fullmatch(r"/documents/(\d{4})/(\d\d)/(\d\d)/(\d{4}-\d{4,6})(?:/[\w-]+)?", path)
        )
    ):
        return Record("register", m[4], f"{REGISTER}/api/v1/documents/{m[4]}.json")
    return None


_MATCHERS = {
    **research_urls.MATCHERS,
    **public_records.MATCHERS,
    "data.epo.org": patents.target,
    "www.nhtsa.gov": _road,
    "nhtsa.gov": _road,
    "api.nhtsa.gov": _road,
    "www.cpsc.gov": _products,
    "www.saferproducts.gov": _products,
    "www.weather.gov": _nws,
    "beta.weather.gov": _nws,
    "api.weather.gov": _nws,
    "forecast.weather.gov": _nws,
    "clinicaltrials.gov": _medical,
    "eutils.ncbi.nlm.nih.gov": _medical,
    "pubmed.ncbi.nlm.nih.gov": _medical,
    "dailymed.nlm.nih.gov": _medical,
    "www.dailymed.nlm.nih.gov": _medical,
    "www.sec.gov": _sec,
    "data.sec.gov": _sec,
    "data.bls.gov": _bls,
    "www.bls.gov": _bls,
    "api.bls.gov": _bls,
    "home.treasury.gov": _treasury,
    "www.federalregister.gov": _register,
    "www.nasdaq.com": finance_urls.nasdaq,
    "nasdaq.com": finance_urls.nasdaq,
}


def target(url: str) -> Record | None:
    p = urlsplit(url)
    matcher = _MATCHERS.get(p.netloc)
    if p.scheme != "https" or matcher is None:
        return None
    pairs = parse_qsl(p.query, keep_blank_values=True)
    q = dict(pairs)
    if len(q) != len(pairs):
        return None
    path = p.path.rstrip("/")
    if p.fragment:
        if (
            matcher is _road
            and p.netloc != "api.nhtsa.gov"
            and not q
            and p.fragment.lower() == "recalls"
        ):
            m = re.fullmatch(r"/vehicle/(\d{4})/([^/]+)/([^/]+)(?:/[^/]*){0,3}", path, re.I)
            return vehicle_record(m[1], unquote(m[2]), unquote(m[3])) if m else None
        return None
    return matcher(p.netloc, path, q, url)
