"""A language's, runtime's or platform's own release data (records_runtime.py,
runtime_releases.py, runtime_reading.py): when the record fires, what each data file gives,
and the record a reading becomes. The data shapes are trimmed to a few entries with invented
versions and dates."""

import asyncio
import json
from datetime import UTC, date, datetime

import pytest

from hearth.answers.evidence.early_reads import EarlyReadSet
from hearth.answers.records.publisher_records import records, style
from hearth.answers.records.runtime import asked, runtime, runtime_name
from hearth.changes.runtime_reading import as_document, read, report
from hearth.changes.runtime_releases import (
    GO,
    K8S_SCHEDULE,
    KUBERNETES,
    NODE,
    POSTGRES,
    PYTHON,
    RUST,
    parse,
    render,
)
from hearth.models import Document, ScrapeOptions

TODAY = date(2026, 11, 26)
READ = datetime(2026, 11, 27, 4, 0, tzinfo=UTC)

# The trigger rule of docs/DESIGN.md section 10, Publisher records named by the question:
# twenty questions each way.
FIRES = {
    "latest Go release": ("go",),
    "current Node.js LTS version": ("node",),
    "latest stable Rust version": ("rust",),
    "latest PostgreSQL 17 minor release": ("postgresql",),
    "latest Kubernetes release": ("kubernetes",),
    "What is the latest Kubernetes release and its date?": ("kubernetes",),
    "latest stable Python version and release date": ("python",),
    "What are the current stable versions and release dates of Python, Node.js (LTS line), "
    "Go and Rust?": ("python", "node", "go", "rust"),
    "When was Ruby 3.4 released?": ("ruby",),
    "Go 1.23 release date": ("go",),
    "Node 22 LTS": ("node",),
    "Which PHP version is current?": ("php",),
    "newest Ruby": ("ruby",),
    "Python 3.13 latest": ("python",),
    "LTS version of Node": ("node",),
    "current python?": ("python",),
    "most recent golang version": ("go",),
    "k8s latest release": ("kubernetes",),
    "Python 3.13.1 release date": ("python",),
    "latest version of PostgreSQL": ("postgresql",),
}
SILENT = [
    "python list sort stable",
    "go to the latest news",
    "how to go about learning rust",
    "node of Ranvier",
    "latest news on Kubernetes security",
    "is sort stable python",
    "On what date was Python 3.15.0 beta 1 released, according to PEP 790?",
    "What new I/O subsystem does the PostgreSQL 18 release announcement credit?",
    "Which PostgreSQL 18 built-in function generates UUIDs of version 7?",
    "kubernetes node version skew policy",
    "Go 1.23 release notes",
    "python version manager",
    "latest version of python requests",
    "latest Ruby on Rails version",
    "latest rust removal spray",
    "Which Python versions Django supports",
    "node version mismatch error",
    "latest Python features",
    "When did the PostgreSQL project announce version 18's general release?",
    "official postgres:17-bookworm image size",
]


@pytest.mark.parametrize("question", FIRES)
def test_the_record_fires_on_a_release_question_naming_the_project(question: str) -> None:
    assert tuple(a.key for a in asked(question)) == FIRES[question]


@pytest.mark.parametrize("question", SILENT)
def test_the_record_is_silent_on_any_other_question(question: str) -> None:
    assert runtime(question, TODAY) == ()


def test_the_registry_names_the_data_file_shown_whole_and_the_named_line() -> None:
    (record,) = records("latest PostgreSQL 17 minor release", TODAY)
    assert record.url == POSTGRES and style(record.url, record.title) == "whole"
    assert asked("latest PostgreSQL 17 minor release")[0].line == "17"
    assert asked("current Node.js LTS version")[0].lts
    # Four projects named; the registry keeps three records a call.
    assert len(records(next(q for q in FIRES if "Rust?" in q), TODAY)) == 3
    assert runtime_name(" Node.js ") == "node" and runtime_name("requests") is None


NODE_DATA = json.dumps(
    [
        {"version": "v27.0.0-alpha.1", "date": "2026-11-16", "lts": False},
        {"version": "v26.2.1", "date": "2026-11-10", "lts": "Lithium"},
        {"version": "v26.2.0", "date": "2026-10-01", "lts": False},
        {"version": "v25.9.0", "date": "2026-03-31", "lts": False},
        {"version": "v24.5.3", "date": "2026-11-09", "lts": "Krypton"},
    ]
)


def test_node_leads_with_the_lts_line_when_asked_and_skips_pre_releases() -> None:
    record = parse("node", NODE_DATA)
    assert record.latest.version == "26.2.1" and record.lts and record.lts.lts == "Lithium"
    text = render(record, "2026-11-27 04:00 UTC", (NODE,), lts=True)
    lines = text.split("\n\n")
    assert lines[1] == "Active LTS line: 26 (Lithium), newest release 26.2.1, released 2026-11-10"
    assert lines[2] == "Latest stable Node.js: 26.2.1, released 2026-11-10"
    assert lines[-1] == f"Data: {NODE} · as of 2026-11-27 04:00 UTC" and len(text) < 700
    named = parse("node", NODE_DATA, asked="24")
    assert named.asked_release and named.asked_release.version == "24.5.3"


def test_python_takes_the_flagged_3x_release_not_2_7() -> None:
    rows = [
        {"name": "Python 2.7.18", "is_latest": True, "release_date": "2020-04-20T00:00:00Z"},
        {"name": "Python 3.15.2", "is_latest": True, "release_date": "2026-10-25T00:00:00Z"},
        {"name": "Python 3.14.9", "is_latest": False, "release_date": "2026-10-25T00:00:00Z"},
        {"name": "Python install manager 26.1", "is_latest": True, "release_date": "2026-11-01"},
        {"name": "Python 3.13.1", "is_latest": False, "release_date": "2024-12-03T00:00:00Z"},
    ]
    record = parse("python", json.dumps(rows), asked="3.13.1")
    assert (record.latest.version, record.latest.date) == ("3.15.2", "2026-10-25")
    assert [r.version for r in record.lines] == ["3.15.2", "3.14.9", "3.13.1"]
    # An exact version the question names is that release.
    assert record.asked_release and record.asked_release.date == "2024-12-03"


GO_TABLE = """var Releases = []*Release{
	{
		Date: Date{2026, 11, 10}, Version: Version{1, 27, 4},
		Security: &FixSummary{
			Packages: []string{"net/http"},
		},
	},
	{
		Date: Date{2026, 11, 10}, Version: Version{1, 26, 11},
	},
	{
		Date: Date{2026, 8, 19}, Version: Version{1, 27, 0},
	},
	{
		Date: Date{2023, 2, 1}, Version: Version{1, 20, 0},
	},
}
"""


def test_go_reads_the_release_table_behind_its_history_page() -> None:
    record = parse("go", GO_TABLE, asked="1.20")
    assert (record.latest.version, record.latest.date) == ("1.27.4", "2026-11-10")
    assert [r.version for r in record.lines] == ["1.27.4", "1.26.11", "1.20"]
    # Before 1.21 a major release is named without its patch number (go1.20).
    assert record.asked_release and record.asked_release.date == "2023-02-01"
    exact = parse("go", GO_TABLE, asked="1.27.0").asked_release
    assert exact is not None and exact.date == "2026-08-19"
    with pytest.raises(ValueError, match="No stable Go"):
        parse("go", "package history\n")


def test_rust_reads_the_channel_date_and_the_rust_package_only() -> None:
    toml = (
        'manifest-version = "2"\ndate = "2026-11-12"\n\n[pkg.cargo]\n'
        'version = "0.101.0 (3acc79c0c 2026-11-05)"\n\n[pkg.rust]\n'
        'version = "1.100.0 (0ef1bc386 2026-11-09)"\n'
    )
    record = parse("rust", toml)
    assert (record.latest.version, record.latest.date) == ("1.100.0", "2026-11-12")
    with pytest.raises(ValueError, match="No Rust version"):
        parse("rust", 'date = "2026-11-12"\n')


def test_postgres_lists_supported_lines_and_finds_an_unsupported_one_asked() -> None:
    rows = [
        {"major": "19", "latestMinor": "0", "relDate": "2026-11-19", "supported": True,
         "current": True},
        {"major": "17", "latestMinor": "12", "relDate": "2026-11-12", "supported": True,
         "current": False},
        {"major": "12", "latestMinor": "22", "relDate": "2024-11-21", "supported": False,
         "current": False},
    ]  # fmt: skip
    record = parse("postgresql", json.dumps(rows), asked="12")
    assert record.latest.version == "19.0" and [r.line for r in record.lines] == ["19", "17"]
    assert record.asked_release and record.asked_release.version == "12.22"


def test_kubernetes_states_both_official_places_when_they_differ() -> None:
    schedule = (
        "schedules:\n"
        "- release: '1.37'\n"
        "  next: {release: 1.37.3, targetDate: '2026-11-25'}\n"
        "  previousPatches:\n"
        "  - {release: 1.37.2, targetDate: '2026-10-13'}\n"
        "  - {release: 1.37.1, targetDate: '2026-09-15'}\n"
        "- release: '1.36'\n"
        "  previousPatches:\n"
        "  - {release: 1.36.6, targetDate: '2026-10-13'}\n"
    )
    record = parse("kubernetes", "v1.37.3\n", schedule)
    assert record.latest.version == "1.37.3" and record.latest.date == ""
    (note,) = record.notes
    assert "stable.txt says 1.37.3 (no date)" in note
    assert "lists 1.37.2 (target date 2026-10-13) as the newest patch released" in note
    assert "1.37.3 as next (target 2026-11-25). Newer: stable.txt." in note
    text = render(record, "2026-11-27 04:00 UTC", (KUBERNETES, K8S_SCHEDULE))
    assert text.split("\n\n")[1] == "Latest stable Kubernetes: 1.37.3" and len(text) < 700
    agreed = parse("kubernetes", "v1.37.2", schedule)
    assert agreed.notes == ()


def test_php_and_ruby_drop_previews_and_read_their_dates() -> None:
    php = {"8": {"8.5": {"version": "8.5.13", "date": "19 Nov 2026"},
                 "8.4": {"version": "8.4.28", "date": "19 Nov 2026"}}}  # fmt: skip
    record = parse("php", json.dumps(php))
    assert (record.latest.version, record.latest.date) == ("8.5.13", "2026-11-19")
    ruby = "- version: 4.1.0-preview1\n  date: 2026-11-20\n- version: 4.0.10\n  date: 2026-11-18\n"
    assert parse("ruby", ruby).latest.version == "4.0.10"
    with pytest.raises(ValueError, match="No stable Ruby"):
        parse("ruby", "- version: 4.1.0-preview1\n")


class Engine:
    """Answers only the addresses of the record asked for; anything else fails the test."""

    def __init__(self, pages: dict[str, Document]) -> None:
        self.pages = pages
        self.asked: list[str] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        assert url in self.pages, url
        assert options is not None and options.fallback is False
        # A cached copy of release data serves for an hour (runtime_reading.LIFETIME_S).
        assert options.max_age_s == 3600
        self.asked.append(url)
        await asyncio.sleep(0)
        return self.pages[url]

    async def close(self) -> None:
        return None


def _doc(url: str, text: str, status: str = "ok") -> Document:
    return Document.model_validate(
        {"url": url, "final_url": url, "status": status, "markdown": text, "fetched_at": READ}
    )


async def test_changes_go_reads_one_file_and_kubernetes_reads_its_two_side_by_side() -> None:
    engine = Engine({GO: _doc(GO, GO_TABLE)})
    found = await read(engine, "go")
    assert engine.asked == [GO] and found.sources == (GO,)
    assert found.text().split("\n\n")[1] == "Latest stable Go: 1.27.4, released 2026-11-10"
    assert found.read_at == "2026-11-27 04:00 UTC"
    schedule = "schedules:\n- release: '1.37'\n  previousPatches:\n  - {release: 1.37.3}\n"
    pages = {KUBERNETES: _doc(KUBERNETES, "v1.37.3"), K8S_SCHEDULE: _doc(K8S_SCHEDULE, schedule)}
    both = await read(Engine(pages), "kubernetes")
    assert both.sources == (KUBERNETES, K8S_SCHEDULE) and both.record is not None


async def test_a_reading_that_holds_no_stable_release_is_a_failure_not_a_record() -> None:
    page = _doc(PYTHON, json.dumps([{"name": "Python 3.16.0a1"}]))
    failed = as_document(page, await report("python", page, None))
    assert failed.status == "error" and failed.markdown == ""
    assert failed.error == f"{PYTHON} holds no stable Python release hearth can read"
    missing = await report("rust", _doc(RUST, "", status="error"), None)
    assert missing.record is None and missing.error and "was not read" in missing.error


async def test_an_evidence_read_of_the_data_file_is_the_record_for_the_line_asked() -> None:
    engine = Engine({NODE: _doc(NODE, NODE_DATA)})
    now = asyncio.get_running_loop().time()
    reads = EarlyReadSet(
        engine, pages=1, until=now + 2, prefer_s=0, most=1, table_query="Node 24 LTS"
    )
    assert reads.begin(NODE)
    task = reads.reading(NODE)
    assert task is not None
    document = await task
    lines = document.markdown.split("\n\n")
    assert document.ok and document.content_type == "text" and engine.asked == [NODE]
    assert lines[:3] == [
        "# Node.js releases",
        "Node.js 24: newest release 24.5.3 (Krypton, 2026-11-09)",
        "Active LTS line: 26 (Lithium), newest release 26.2.1, released 2026-11-10",
    ]
    reads.abandon()
