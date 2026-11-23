"""Map a public record view to the same record at its publisher. Other views fall through."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
CPSC = "https://www.saferproducts.gov/RestWebServices/Recall?"
NHTSA = "https://api.nhtsa.gov/recalls/recallsByVehicle?"
SEC = "https://data.sec.gov/"
NWS = "https://api.weather.gov"


@dataclass(frozen=True, slots=True)
class Record:
    kind: str
    key: str
    endpoint: str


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


def _vehicle(year: str, make: str, model: str) -> Record | None:
    if re.fullmatch(r"(?:19|20)\d\d", year) and all(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 +.-]{0,49}", v) for v in (make, model)
    ):
        query = urlencode({"make": make, "model": model, "modelYear": year})
        return Record("vehicle", f"{year} {make} {model}".upper(), NHTSA + query)
    return None


def target(url: str) -> Record | None:  # noqa: PLR0911,PLR0912 - exact publisher routes
    p = urlsplit(url)
    if p.scheme != "https" or p.netloc != p.hostname:
        return None
    host, path = p.netloc, p.path.rstrip("/")
    pairs = parse_qsl(p.query, keep_blank_values=True)
    q = dict(pairs)
    if len(q) != len(pairs):
        return None
    if host in {"www.nhtsa.gov", "nhtsa.gov"} and not q and p.fragment.lower() == "recalls":
        m = re.fullmatch(r"/vehicle/(\d{4})/([^/]+)/([^/]+)(?:/[^/]*){0,3}", path, re.I)
        return _vehicle(m[1], unquote(m[2]), unquote(m[3])) if m else None
    if p.fragment:
        return None
    if (
        host == "api.nhtsa.gov"
        and path == "/recalls/recallsByVehicle"
        and set(q) == {"modelYear", "make", "model"}
    ):
        return _vehicle(q["modelYear"], q["make"], q["model"])
    if (
        host == "www.cpsc.gov"
        and not q
        and re.fullmatch(r"/Recalls/\d{4}/[\w%-]{1,420}", path, re.I)
    ):
        return Record("product", url, CPSC + urlencode({"format": "json", "RecallURL": url}))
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
        return _weather(path, q)
    if (
        host == "api.weather.gov"
        and path == "/alerts/active"
        and set(q) == {"area"}
        and re.fullmatch("[A-Z]{2}", q["area"])
    ):
        return Record("alerts", q["area"], url)
    if (
        host == "clinicaltrials.gov"
        and not q
        and (m := re.fullmatch(r"/(?:study|ct2/show)/(NCT\d{8})", path))
    ):
        return Record("trial", m[1], f"https://clinicaltrials.gov/api/v2/studies/{m[1]}")
    if (
        host == "pubmed.ncbi.nlm.nih.gov"
        and not q
        and (m := re.fullmatch(r"/([1-9]\d{0,8})", path))
    ):
        return Record(
            "pubmed",
            m[1],
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id="
            + m[1]
            + "&retmode=xml&tool=hearth",
        )
    if (
        host == "dailymed.nlm.nih.gov"
        and path in {"/dailymed/drugInfo.cfm", "/dailymed/fda/fdaDrugXsl.cfm"}
        and set(q) == {"setid"}
        and re.fullmatch(UUID, q["setid"])
    ):
        key = q["setid"].lower()
        return Record(
            "label", key, f"https://dailymed.nlm.nih.gov/dailymed/services/v2/spls/{key}.xml"
        )
    if (
        host == "www.sec.gov"
        and path == "/edgar/browse"
        and set(q) == {"CIK"}
        and re.fullmatch(r"\d{1,10}", q["CIK"])
    ):
        key = q["CIK"].zfill(10)
        return Record("sec", key, f"{SEC}submissions/CIK{key}.json")
    if (
        host == "data.sec.gov"
        and not q
        and (m := re.fullmatch(r"/api/xbrl/companyfacts/CIK(\d{10})\.json", path))
    ):
        return Record("facts", m[1], url)
    if (
        host in {"data.bls.gov", "www.bls.gov"}
        and not q
        and (m := re.fullmatch(r"/timeseries/([A-Z][A-Z0-9]{3,24})", path))
    ):
        return Record("bls", m[1], "https://api.bls.gov/publicAPI/v1/timeseries/data/" + m[1])
    if (
        url.startswith(TREASURY + "TextView?")
        and q.get("type") == "daily_treasury_yield_curve"
        and q.keys() == {"type", "field_tdr_date_value_month"}
    ):
        month = q["field_tdr_date_value_month"]
        if re.fullmatch(r"(?:19|20)\d\d(?:0[1-9]|1[0-2])", month):
            return Record(
                "treasury",
                month,
                TREASURY
                + "pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month="
                + month,
            )
    if (
        host == "www.federalregister.gov"
        and not q
        and (
            m := re.fullmatch(r"/documents/(\d{4})/(\d\d)/(\d\d)/(\d{4}-\d{4,6})(?:/[\w-]+)?", path)
        )
    ):
        return Record(
            "register", m[4], f"https://www.federalregister.gov/api/v1/documents/{m[4]}.json"
        )
    return None
