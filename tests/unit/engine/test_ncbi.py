"""NCBI record pages read from E-utilities: small made-up records in the documented shapes."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.engine import Engine
from hearth.engine.adapters import ncbi
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.models import ScrapeOptions
from tests.support.engine_defaults import NullCache, SchemeGate

SITE = "https://www.ncbi.nlm.nih.gov"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


def _summary(uid: str, record: object) -> dict[str, object]:
    return {"header": {"type": "esummary"}, "result": {"uids": [uid], uid: record}}


GENE = {
    "uid": "99",
    "name": "MDU1",
    "description": "made-up protein 1",
    "otheraliases": "ABC1, XYZ2",
    "chromosome": "4",
    "maplocation": "4q11",
    "genomicinfo": [{"chraccver": "NC_000004.12", "chrstart": 999, "chrstop": 499, "exoncount": 7}],
    "summary": "This gene does made-up things.",
    "organism": {"scientificname": "Homo sapiens", "commonname": "human", "taxid": 9606},
}

CLINVAR = {
    "uid": "55",
    "title": "NM_000000.1(MDU1):c.5A>G (p.Lys2Arg)",
    "accession_version": "VCV000000055.3",
    "obj_type": "single nucleotide variant",
    "genes": [{"symbol": "MDU1", "geneid": "99"}],
    "protein_change": "K2R",
    "molecular_consequence_list": ["missense variant"],
    "germline_classification": {
        "description": "Uncertain significance",
        "review_status": "criteria provided, single submitter",
        "last_evaluated": "2025/01/02 00:00",
        "trait_set": [{"trait_name": "Made-up syndrome"}],
    },
    "clinical_impact_classification": {"description": "", "last_evaluated": "1/01/01 00:00"},
    "variation_set": [
        {
            "cdna_change": "c.5A>G",
            "canonical_spdi": "NC_000004.12:500:T:C",
            "variation_loc": [
                {"status": "current", "assembly_name": "GRCh38", "chr": "4", "start": "501"}
            ],
        }
    ],
    "supporting_submissions": {"scv": ["SCV1", "SCV2"], "rcv": ["RCV1"]},
}

SNP = {
    "uid": "123",
    "snp_id": 123,
    "chr": "4",
    "chrpos": "4:501",
    "spdi": "NC_000004.12:500:T:C",
    "snp_class": "snv",
    "fxn_class": "missense_variant",
    "genes": [{"name": "MDU1", "gene_id": "99"}],
    "clinical_significance": "benign,pathogenic",
    "global_mafs": [{"study": "Made", "freq": "C=0.25/10"}],
    "docsum": "HGVS=NC_000004.12:g.501T>C,NM_000000.1:c.5A>G|SEQ=[T/C]",
}

GENBANK = """LOCUS       NM_000000               12 bp    mRNA    linear   PRI 01-JAN-2026
DEFINITION  Homo sapiens made-up protein 1 (MDU1), mRNA.
ACCESSION   NM_000000
VERSION     NM_000000.1
FEATURES             Location/Qualifiers
     gene            1..12
ORIGIN
        1 atgcatgcat gc
//

"""


def _raw(url: str, body: bytes) -> RawResource:
    return RawResource(url, url, 200, {}, body, datetime.now(UTC))


def _parse(url: str, body: bytes) -> str:
    record = ncbi.target(url)
    assert record is not None
    return (
        AdapterCapture("ncbi", url, (_raw(record.endpoint, body),)).parse(ScrapeOptions()).markdown
    )


def _json(url: str, uid: str, record: object) -> str:
    return _parse(url, json.dumps(_summary(uid, record)).encode())


@pytest.mark.parametrize(
    ("path", "kind", "key"),
    [
        ("/gene/7157", "gene", "7157"),
        ("/gene/7157/#summary", "gene", "7157"),
        ("/clinvar/variation/12375/", "clinvar", "12375"),
        ("/snp/rs7412", "snp", "7412"),
        ("/nuccore/NM_000546", "nuccore", "NM_000546"),
        ("/nuccore/NM_000546.6", "nuccore", "NM_000546.6"),
        ("/protein/NP_000537", "protein", "NP_000537"),
        ("/protein/P04637", "protein", "P04637"),
    ],
)
def test_record_pages_name_one_record(path: str, kind: str, key: str) -> None:
    for host in (SITE, "https://ncbi.nlm.nih.gov"):
        found = ncbi.target(host + path)
        assert found is not None and (found.kind, found.key) == (kind, key)
        assert found.endpoint.startswith(EUTILS) and "tool=hearth" in found.endpoint
        assert "email" not in found.endpoint


@pytest.mark.parametrize(
    "path",
    [
        "/gene/?term=tp53",
        "/gene/7157/ortholog",
        "/gene/TP53",
        "/snp/?term=rs7412",
        "/clinvar/?term=tp53",
        "/nuccore/NM_000546?report=fasta",
        "/nuccore/123456",
        "/protein/1TUP_A",
        "/pmc/articles/PMC1/",
        "/books/NBK1/",
    ],
)
def test_other_pages_stay_with_the_browser(path: str) -> None:
    assert ncbi.target(SITE + path) is None


def test_a_gene_states_names_place_and_summary() -> None:
    markdown = _json(f"{SITE}/gene/99", "99", GENE)

    assert markdown.startswith("# MDU1 - made-up protein 1")
    assert "Organism: Homo sapiens (human), taxid 9606" in markdown
    assert "Also known as: ABC1, XYZ2" in markdown
    assert "Location: 4q11 (chromosome 4)" in markdown
    # E-utilities counts from zero and lists the start of a reverse-strand gene first.
    assert "NC_000004.12: 500..1000, reverse strand" in markdown
    assert "Exon count: 7" in markdown
    assert "## Summary\n\nThis gene does made-up things." in markdown


def test_a_variation_states_each_classification_and_its_review() -> None:
    markdown = _json(f"{SITE}/clinvar/variation/55/", "55", CLINVAR)

    assert markdown.startswith("# NM_000000.1(MDU1):c.5A>G (p.Lys2Arg)")
    assert "VCV000000055.3" in markdown
    assert "## Germline classification\n\nUncertain significance" in markdown
    assert "Review status: criteria provided, single submitter" in markdown
    assert "Last evaluated: 2025/01/02" in markdown
    assert "Conditions: Made-up syndrome" in markdown
    assert "Clinical impact" not in markdown
    assert "GRCh38 chr4:501" in markdown
    assert "Submissions: 2 (SCV), 1 condition records (RCV)" in markdown


def test_a_snp_states_position_frequencies_and_names() -> None:
    markdown = _json(f"{SITE}/snp/rs123", "123", SNP)

    assert markdown.startswith("# rs123")
    assert "Position (GRCh38): 4:501" in markdown
    assert "Gene: MDU1 (99)" in markdown
    assert "| Made | C | 0.25 | 10 |" in markdown
    assert "NM_000000.1:c.5A>G" in markdown
    assert "benign, pathogenic" in markdown


def test_a_merged_snp_says_which_record_answers() -> None:
    markdown = _json(f"{SITE}/snp/rs5", "5", {**SNP, "uid": "5"})

    assert "rs5 was merged into rs123" in markdown


@pytest.mark.parametrize("kind", ["nuccore", "protein"])
def test_a_sequence_record_keeps_the_flat_file(kind: str) -> None:
    markdown = _parse(f"{SITE}/{kind}/NM_000000", GENBANK.encode())

    assert markdown.startswith("# Homo sapiens made-up protein 1 (MDU1), mRNA.")
    assert "## Features\n\n```\nFEATURES" in markdown
    assert "## Sequence\n\n```\nORIGIN" in markdown
    assert "atgcatgcat gc" in markdown


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/nuccore/NM_000001", GENBANK.encode()),
        ("/nuccore/NM_000000", b"<html>busy</html>"),
        ("/nuccore/NM_000000", b""),
        ("/gene/99", b"[]"),
        ("/gene/99", b'{"result": []}'),
        ("/gene/99", b'{"error": "API rate limit exceeded"}'),
        ("/gene/99", json.dumps(_summary("99", [])).encode()),
        ("/gene/99", json.dumps(_summary("99", {"uid": "99"})).encode()),
        ("/gene/99", json.dumps(_summary("99", {"error": "Search Backend failed"})).encode()),
        ("/snp/rs123", json.dumps(_summary("123", {"uid": "123"})).encode()),
        ("/clinvar/variation/55", json.dumps(_summary("55", {"uid": "55"})).encode()),
    ],
)
def test_an_answer_that_is_not_the_record_is_refused(path: str, body: bytes) -> None:
    with pytest.raises(ValueError):
        _parse(SITE + path, body)


def _site(request: httpx.Request) -> httpx.Response:
    db = request.url.params.get("db")
    if request.url.path.endswith("esummary.fcgi"):
        uid = request.url.params["id"]
        record = GENE if uid == "99" else {"uid": uid, "error": "cannot get document summary"}
        return httpx.Response(200, json=_summary(uid, record))
    assert db in {"nuccore", "protein"}
    spaced = "+".join("Failed to retrieve sequence")
    return httpx.Response(400, text=f"+Error%3A+{spaced}%0A")


@pytest.fixture
async def engine() -> AsyncIterator[Engine]:
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    gate = SchemeGate()
    built = Engine(
        settings,
        gate=gate,
        cache=NullCache(),
        direct=DirectClient(gate, transport=httpx.MockTransport(_site)),
    )
    yield built
    await built.close()


async def test_a_record_page_is_answered_by_the_data_service(engine: Engine) -> None:
    found = await engine.scrape(f"{SITE}/gene/99", ScrapeOptions(fresh=True))

    assert (found.status, found.tier, found.url) == ("ok", "adapter", f"{SITE}/gene/99")
    assert "made-up things" in found.markdown


@pytest.mark.parametrize("path", ["/gene/5", "/snp/rs5", "/nuccore/NM_999999"])
async def test_a_record_that_does_not_exist_is_not_found(engine: Engine, path: str) -> None:
    found = await engine.scrape(SITE + path, ScrapeOptions(fresh=True))

    assert (found.status, found.tier) == ("not_found", "adapter")
