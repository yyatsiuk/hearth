"""PubChem record pages read from PUG View: small made-up records in the documented shapes."""

import json
import time
from datetime import UTC, datetime

import httpx
import pytest

from hearth.config import Settings
from hearth.engine.adapters import pubchem
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.adapters.fetch import FetchContext, fetch
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import SchemeGate

SITE = "https://pubchem.ncbi.nlm.nih.gov"
VIEW = f"{SITE}/rest/pug_view/data"


def _text(*strings: str) -> dict[str, object]:
    return {"StringWithMarkup": [{"String": s} for s in strings]}


def _info(value: dict[str, object], **extra: object) -> dict[str, object]:
    return {"ReferenceNumber": 1, "Value": value, **extra}


def _section(heading: str, *info: dict[str, object], **extra: object) -> dict[str, object]:
    return {"TOCHeading": heading, "Information": list(info), **extra}


RECORD = {
    "Record": {
        "RecordType": "CID",
        "RecordNumber": 77,
        "RecordTitle": "Madeupol",
        "Section": [
            _section("Structures", Section=[_section("2D Structure", _info({"Boolean": [True]}))]),
            _section(
                "Chemical and Physical Properties",
                Section=[
                    {
                        "TOCHeading": "Computed Properties",
                        "DisplayControls": {"CreateTable": {"FromInformationIn": "Subsections"}},
                        "Section": [
                            _section(
                                "Molecular Weight",
                                _info(
                                    {**_text("120.5"), "Unit": "g/mol"},
                                    Reference=["Computed by a made-up tool"],
                                ),
                            )
                        ],
                    },
                    _section("Melting Point", _info({"Number": [135.5], "Unit": "°C"})),
                    _section("Boiling Point", _info(_text("140 | decomposes"))),
                    _section(
                        "Crystal Data",
                        _info(
                            {"ExternalDataURL": [f"{SITE}/x.png"], "MimeType": "image/png"},
                        ),
                    ),
                ],
            ),
            _section(
                "Names and Identifiers",
                _info(_text(*(f"name-{n}" for n in range(60)))),
                TOCHeading="Depositor-Supplied Synonyms",
            ),
            _section("Interactions", _info({"ExternalTableName": "pdb"})),
            _section(
                "Formulations",
                _info(
                    {"Binary": ["IkZvcm0iLCJEb3NlIgoiVGFibGV0IiwiODEi"], "MimeType": "text/csv"},
                ),
            ),
            _section(
                "Classification",
                _info(_text("alpha"), Name="Class"),
                _info(_text("beta"), Name="Kind"),
                DisplayControls={"CreateTable": {"FromInformationIn": "ThisSection"}},
            ),
        ],
        "Reference": [{"ReferenceNumber": 1, "SourceName": "Made-up Bank"}],
    }
}


def _raw(url: str, payload: object) -> RawResource:
    return RawResource(url, url, 200, {}, json.dumps(payload).encode(), datetime.now(UTC))


def _parse(payload: object, url: str = f"{SITE}/compound/77") -> str:
    raw = _raw(f"{VIEW}/compound/77/JSON", payload)
    return AdapterCapture("pubchem", url, (raw,)).parse(ScrapeOptions()).markdown


@pytest.mark.parametrize(
    ("path", "kind", "key"),
    [
        ("/compound/2244", "compound", "2244"),
        ("/compound/2244#section=Boiling-Point", "compound", "2244"),
        ("/compound/Acetic%20acid", "compound", "Acetic acid"),
        ("/substance/347827282", "substance", "347827282"),
        ("/gene/7157", "gene", "7157"),
        ("/protein/P04637/", "protein", "P04637"),
        ("/bioassay/1000", "bioassay", "1000"),
    ],
)
def test_record_pages_name_one_record(path: str, kind: str, key: str) -> None:
    found = pubchem.target(SITE + path)
    assert found is not None and (found.kind, found.key) == (kind, key)


@pytest.mark.parametrize(
    "url",
    [
        f"{SITE}/",
        f"{SITE}/compound/2244/toxicity",
        f"{SITE}/compound/2244?from=search",
        f"{SITE}/substance/aspirin",
        f"{SITE}/gene/TP53",
        f"{SITE}/#query=aspirin",
        f"{SITE}/docs/pug-rest",
        "https://example.com/compound/2244",
    ],
)
def test_other_pages_stay_with_the_browser(url: str) -> None:
    assert pubchem.target(url) is None


def test_a_record_reads_as_headed_sections_with_units_and_tables() -> None:
    markdown = _parse(RECORD)

    assert markdown.startswith("# Madeupol\n\nPubChem CID 77")
    assert "## Chemical and Physical Properties" in markdown
    assert "### Melting Point\n\n135.5 °C (Made-up Bank)" in markdown
    assert "| Molecular Weight | 120.5 g/mol | Computed by a made-up tool |" in markdown
    assert markdown.index("Computed Properties") < markdown.index("Melting Point")
    assert "140 | decomposes" in markdown
    assert "| Form | Dose |\n|---|---|\n| Tablet | 81 |" in markdown
    assert "| Class | alpha |" in markdown and "| Kind | beta |" in markdown
    # Pictures are left out, with the sections that held nothing else.
    assert "2D Structure" not in markdown and "x.png" not in markdown
    assert "Structures\n" not in markdown and "Crystal Data" not in markdown
    # A long list from depositors is cut; a table the record only names is said, not invented.
    assert "name-39" in markdown and "name-40" not in markdown
    assert "20 more not listed" in markdown
    assert "## Interactions\n\n[Table on the PubChem page; its rows are not in this record.]" in (
        markdown
    )


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"Record": []},
        {"Record": {"RecordTitle": "x", "Section": []}},
        {"Record": {"RecordTitle": "x", "Section": [{"TOCHeading": "Empty"}, "odd"]}},
        {"Record": {"RecordTitle": "x", "Section": [{"Information": [{"Value": []}, 3]}]}},
    ],
)
def test_a_record_without_content_is_refused_not_raised_oddly(payload: object) -> None:
    with pytest.raises(ValueError):
        _parse(payload)


def _site(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url == f"{SITE}/rest/pug/compound/name/made%20up/cids/JSON":
        return httpx.Response(200, json={"IdentifierList": {"CID": [77, 78]}})
    if url == f"{VIEW}/compound/77/JSON":
        return httpx.Response(200, json=RECORD)
    return httpx.Response(404, json={"Fault": {"Code": "PUGVIEW.NotFound"}})


async def _no_browser(url: str) -> RawResource:
    raise AssertionError("No browser requests")


async def test_a_name_is_resolved_to_its_first_compound() -> None:
    page = f"{SITE}/compound/made%20up"
    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(_site)) as direct:
        ctx = FetchContext(
            page, direct, SchemeGate(), _no_browser, Settings(), time.monotonic() + 10
        )
        capture = await fetch(ctx, ScrapeOptions())

    assert capture is not None and capture.name == "pubchem" and len(capture.resources) == 2
    found = capture.parse(ScrapeOptions())
    assert found.url == page and found.status == "ok"
    assert 'Name "made up" resolved to CID 77 (also 78)' in found.markdown


def test_named_lists_are_one_table_and_a_label_does_not_repeat_its_heading() -> None:
    columns = {"Name": ["Drug", "Use"]}
    record = {
        "RecordType": "CID",
        "RecordNumber": 77,
        "RecordTitle": "Madeupol",
        "Section": [
            _section(
                "Essential List",
                _info(_text("madeupol", "madeupol salt"), Name="Drug"),
                _info(_text("pain", "fever"), Name="Use"),
                DisplayControls={"CreateTable": {"ColumnsFromNamedLists": columns}},
            ),
            _section("Code Number", _info(_text("185"), Name="Code Number")),
        ],
    }

    markdown = _parse({"Record": record})

    assert "| Drug | Use |\n|---|---|\n| madeupol | pain |\n| madeupol salt | fever |" in markdown
    assert "## Code Number\n\n185" in markdown
