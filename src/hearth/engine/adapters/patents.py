"""Occasional European Patent Office publication and linked-data lookups."""

import json
import re
from datetime import date, datetime
from urllib.parse import urlencode
from xml.etree.ElementTree import Element

from defusedxml.ElementTree import fromstring

from hearth.engine.adapters.official_queries import Record, Summary

ORIGIN = "https://data.epo.org"
PUBLICATION = "/linked-data/data/publication/EP"
REST = "/publication-server/rest/v1.2/publication-dates/"
# This fixed SELECT cannot contact another SPARQL service. Only literal values can vary.
_QUERY = """PREFIX p: <http://data.epo.org/linked-data/def/patent/>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
SELECT DISTINCT ?pub ?title ?name ?published ?filed WHERE {
 ?app <http://www.w3.org/2006/vcard/ns#fn> "APPLICANT" .
 ?pub p:applicantVC ?app ; p:publicationDate ?published ;
    p:titleOfInvention ?title ; p:application ?application .
 ?application p:filingDate ?filed .
 BIND("APPLICANT" AS ?name)
 FILTER(?published >= "START"^^xsd:date && ?published <= "END"^^xsd:date &&
    lang(?title)="en" && contains(lcase(str(?title)), "TOPIC"))
} ORDER BY DESC(?published) LIMIT 8"""
# Full-match the documented example, never forward arbitrary SPARQL from an address.
_PATTERN = (
    re.escape(" ".join(_QUERY.split()))
    .replace("APPLICANT", r"([\w .,()&-]{1,100})", 1)
    .replace("APPLICANT", r"\1")
    .replace("START", r"(\d{4}-\d\d-\d\d)")
    .replace("END", r"(\d{4}-\d\d-\d\d)")
    .replace("TOPIC", r"([\w -]{1,100})")
)
_EP = r"(\d{7})/([AB][1-9])"
_XML = r"(\d{8})/patents/EP(\d{7})NW([AB][1-9])/document\.xml"


def target(_host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    if not q and (m := re.fullmatch(REST + _XML, path)):
        return Record("ep_xml", m[2] + m[3], url)
    if not q and (m := re.fullmatch(PUBLICATION + "/" + _EP + r"/-(?:\.json)?", path)):
        key = m[1] + m[2]
        # A linked-data item can contain only its URI. The graph still supplies its date.
        uri = f"http://data.epo.org{PUBLICATION}/{m[1]}/{m[2]}/-"
        query = (
            f"SELECT ?published WHERE {{ <{uri}> "
            "<http://data.epo.org/linked-data/def/patent/publicationDate> ?published } LIMIT 2"
        )
        endpoint = ORIGIN + "/linked-data/query?" + urlencode({"query": query, "output": "json"})
        return Record("ep_publication", key, endpoint)
    if (
        path in {"/linked-data/query", "/linked-data/sparql-query"}
        and set(q) <= {"query", "output"}
        and q.get("output", "json") == "json"
        and (m := re.fullmatch(_PATTERN, " ".join(q.get("query", "").split())))
    ):
        try:
            if date.fromisoformat(m[2]) > date.fromisoformat(m[3]):
                return None
        except ValueError:
            return None
        endpoint = (
            ORIGIN + "/linked-data/query?" + urlencode({"query": q["query"], "output": "json"})
        )
        return Record("ep_search", f"{m[1]} · {m[4]} · {m[2]} to {m[3]}", endpoint)
    return _native_list(path, q)


def _native_list(path: str, q: dict[str, str]) -> Record | None:  # noqa: PLR0911
    # These are EPO Linked Data API properties, including a named technical classification.
    filters = {
        "applicantVC.fn",
        "min-publicationDate",
        "max-publicationDate",
        "titleOfInvention",
        "classificationIPCInventive",
        "classificationCPCInventive",
    }
    if path not in {PUBLICATION, PUBLICATION + ".json"} or not filters.intersection(q):
        return None
    if (
        q.keys() - (filters | {"_page", "_pageSize", "_lang", "_properties"})
        or q.get("_lang", "en") != "en"
    ):
        return None
    props = "titleOfInvention,applicantVC.fn,application.filingDate"
    if q.get("_properties", props) != props or not re.fullmatch(
        r"[1-9]|10", q.get("_pageSize", "8")
    ):
        return None
    if not re.fullmatch(r"0|[1-9]\d?", q.get("_page", "0")):
        return None
    try:
        since = date.fromisoformat(q["min-publicationDate"])
        until = date.fromisoformat(q["max-publicationDate"])
    except (ValueError, KeyError):
        return None
    if until < since or any(not value or len(value) > 180 for value in q.values()):
        return None
    endpoint = (
        ORIGIN
        + PUBLICATION
        + ".json?"
        + urlencode(
            {**q, "_lang": "en", "_properties": props, "_pageSize": q.get("_pageSize", "8")}
        )
    )
    return Record("ep_list", f"{since} to {until}", endpoint)


def publications(record: Record, body: bytes) -> Summary:
    rows = json.loads(body)["result"]["items"]
    fields = []
    for row in rows:
        url = _publication_uri(row["_about"])
        applicants = row.get("applicantVC") or []
        if isinstance(applicants, dict):
            applicants = [applicants]
        names = ", ".join(r["fn"] for r in applicants if r.get("fn"))
        title = row.get("titleOfInvention") or row["label"]
        if isinstance(title, list):
            title = " / ".join(title)
        fields.append(
            f"[{title}]({url}) · {row['label']} · applicant {names or 'not supplied'} "
            f"· filed {row['application'].get('filingDate', 'unspecified')} "
            f"· published {row['publicationDate']}"
        )
    return Summary(
        "EPO publications · " + record.key,
        tuple(fields) or ("No publications on this page.",),
        ("applicant at publication", "filing and publication dates"),
    )


def _publication_uri(uri: str) -> str:
    match = re.fullmatch(r"https?://data\.epo\.org" + PUBLICATION + "/" + _EP + "/-", uri)
    if not match:
        raise ValueError("Invalid EP publication URI")
    return f"{ORIGIN}{PUBLICATION}/{match[1]}/{match[2]}/-"


def search(record: Record, body: bytes) -> Summary:
    data = json.loads(body)
    fields = []
    for binding in data["results"]["bindings"]:
        url = _publication_uri(binding["pub"]["value"])
        fields.append(
            f"[{binding['title']['value']}]({url}) · applicant {binding['name']['value']} "
            f"· filed {binding['filed']['value']} · published {binding['published']['value']}"
        )
    return Summary(
        "EPO · " + record.key,
        tuple(fields) or ("No matching European publications.",),
        (
            "English title contains topic",
            "exact publication applicant",
            "publication date range",
            "up to 8 records",
        ),
    )


def resolve(record: Record, body: bytes) -> Record:
    bindings = json.loads(body)["results"]["bindings"]
    if len(bindings) != 1:
        raise ValueError("Missing or ambiguous EP publication date")
    day = date.fromisoformat(bindings[0]["published"]["value"]).strftime("%Y%m%d")
    number, kind = record.key[:7], record.key[7:]
    return Record(
        "ep_xml", record.key, f"{ORIGIN}{REST}{day}/patents/EP{number}NW{kind}/document.xml"
    )


def _titles(root: Element) -> dict[str, str]:
    titles = {}
    lang = ""
    for node in root.findall(".//B540/*"):
        if node.tag == "B541":
            lang = node.text or ""
        if node.tag == "B542" and node.text:
            titles[lang] = node.text
    return titles


def xml(record: Record, body: bytes) -> Summary:
    root = fromstring(body)
    if (
        root.tag != "ep-patent-document"
        or root.get("country") != "EP"
        or (root.get("doc-number", "") + root.get("kind", "")) != record.key
    ):
        raise ValueError("Different EPO publication")
    titles = _titles(root)
    title = titles.get("en") or next(iter(titles.values()), "EP " + record.key)
    filed = root.findtext(".//B220/date")
    if not filed:
        raise ValueError("Missing EPO filing date")
    parties = []
    for label, path in [
        ("Applicant at publication", "B710/B711"),
        ("Proprietor at grant", "B730/B731"),
    ]:
        names = [n.text for n in root.findall(".//" + path + "/snm") if n.text]
        if names:
            parties.append(label + ": " + ", ".join(names))
    claims = root.find("claims[@lang='en']")
    if claims is None:
        claims = root.find("claims")
    claim = (
        next((n for n in claims.findall("claim") if (n.get("num") or "").lstrip("0") == "1"), None)
        if claims is not None
        else None
    )
    wording = " ".join("".join(claim.itertext()).split()) if claim is not None else ""
    return Summary(
        title,
        (
            f"EPO · EP{record.key} · filed {datetime.strptime(filed, '%Y%m%d').date()} "
            f"· published {date.fromisoformat(root.attrib['date-publ'])}",
            *(parties or ["Applicant or proprietor not supplied."]),
            (
                f"Claim 1 ({claims.get('lang', 'language unspecified')}): {wording}"
                if claims is not None and wording
                else "Claim 1 not supplied in this publication XML."
            ),
        ),
        ("European Patent Office", "filing date", "applicant", "first claim"),
    )
