"""Check the options in rendered instructions against the two installed interfaces."""

import ast
import re
from functools import cache
from pathlib import Path

import pytest
from typer.core import TyperGroup
from typer.main import get_command

from hearth.answers.data.reply import render_data
from hearth.answers.evidence.reply_notes import _advice
from hearth.changes.render import render_changes
from hearth.cli import app
from hearth.daemon.offer_home_check import CheckError, check_ask
from hearth.daemon.tool_registry import catalog
from hearth.models import (
    BlockInfo,
    CrawlReport,
    CrawlResult,
    Diagnostics,
    MapReport,
    SearchResponse,
)
from hearth.output.batch import _note, render_batch
from hearth.output.render import (
    render_crawl_report,
    render_document,
    render_map,
    render_outline_document,
)
from hearth.reading.timing import timeout_step
from hearth.tools.caller import Surface, arg, notice_budget, replying
from tests.support.cli_help import help_text
from tests.support.fake_engine import page
from tests.unit.test_changes_render import _many

URL = "https://example.org/manual"
_FLAG = re.compile(r"(?<!\w)(--[a-z][a-z-]+|-o)\b")


@cache
def _help(command: str) -> set[str]:
    # Only the options table, as a command's description can refer to another command.
    table = help_text(app, *command.split()).partition("─ Options ")[2]
    assert table
    target = get_command(app)
    for name in command.split():
        assert isinstance(target, TyperGroup)
        target = target.commands[name]
    declared = {
        flag for p in target.params for flag in (*p.opts, *p.secondary_opts) if not p.hidden
    }
    return set(_FLAG.findall(table)) & declared


# One `save(...)` call in a hint; its paths hold no parentheses.
_SAVE_CALL = re.compile(r"save\(([^()]*)\)")


def _check(surface: Surface, command: str, hint: str) -> None:
    if surface == "cli":
        assert not re.search(
            r"\b(?:[a-z]+_[a-z]+|offset=|section=|fresh=|scrape\()", hint.replace("home_check", "")
        )
        for line in hint.splitlines():
            target = command
            if "hearth scrape URL" in line:
                target = "scrape"
            elif "hearth crawl " in line:
                target = "crawl"
            assert set(_FLAG.findall(line)) <= _help(target), line
    else:
        assert not _FLAG.search(hint)
        specs = {t["name"]: t["inputSchema"]["properties"] for t in catalog("all").tools}
        for line in hint.splitlines():
            if line.startswith(("--- page ", "--- end of page ")):  # delimiter lines, not hints
                continue
            for call in _SAVE_CALL.findall(line):
                assert set(re.findall(r"\b([a-z_]+)(?==)", call)) <= set(specs["save"]), line
            rest = _SAVE_CALL.sub("save", line)
            target = "scrape" if "scrape(" in rest or "Call scrape" in rest else command
            keys = re.findall(r"\b([a-z][a-z_]+)(?==)", rest)
            keys += re.findall(r"\b([a-z]+_[a-z]+)\b", rest.replace("home_check", ""))
            for key in keys:
                assert key in specs[target], line


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_page_and_outline_suggestions_use_real_options(surface: Surface) -> None:
    doc = page(URL, text="# Manual\n\n" + "roll " * 1500).model_copy(
        update={
            "cached": True,
            "meta": {"html_source": "http_first"},
            "diagnostics": Diagnostics(
                warnings=("incomplete: still loading when the time ran out",)
            ),
        }
    )
    failure = doc.model_copy(
        update={
            "status": "error",
            "block": BlockInfo(
                kind="timeout", evidence="Deadline", suggestion=timeout_step(None, remembered=True)
            ),
        }
    )
    for name in ("scrape", "outline"):
        with replying(surface, name):
            render = render_outline_document if name == "outline" else render_document
            for result in (render(doc), render(failure)):
                notes = result.split("--- page content")[0]
                _check(surface, name, notes)
            if name == "scrape":
                reply = render_document(doc, 200)
                _check(surface, name, reply.split("--- page content")[0])
                _check(surface, name, reply.splitlines()[-1])
                assert ("--no-browser-http" if surface == "cli" else "browser_http=false") in reply
            else:
                assert (
                    "--section N" if surface == "cli" else 'section="<number or title>"'
                ) in render(doc)


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_data_offer_and_map_hints_name_options_on_the_target(surface: Surface) -> None:

    with replying(surface, "offers"), pytest.raises(CheckError) as exc:
        check_ask({})
    _check(surface, "offers home_check" if surface == "cli" else "offers", str(exc.value))
    with replying(surface, "map"):
        report = MapReport(urls=(URL,), total=2, scope="/", in_scope=2)
        hint = render_map((URL,), report=report).splitlines()[0]
        _check(surface, "map", hint)
    with replying(surface, "scrape"):
        doc = page(URL)
        data = render_data('{"items":[{"n":1},{"n":2},{"n":3}]}', "json", None, 5, doc.fetched_at)
        assert data
        _check(surface, "scrape", data.footer)


def test_table_hint_fits_the_original_row_budget_and_preserves_source_cells() -> None:
    from hearth.output.table_hints import row_hints  # noqa: PLC0415

    original = (
        "Rows: 100 matched · 96 omitted. Next rows: offset=4 "
        "with the same query, or a larger max_chars."
    )
    cells = "\n| Column |\n|---|\n| Keep offset=42, save_to and --fresh literally. |"
    for target in ("scrape", "batch_scrape"):
        with replying("cli", target):
            text = row_hints(original + cells)
            assert text.endswith(cells) and len(text) <= len(original + cells)
            _check("cli", target.replace("_", "-"), text.splitlines()[0])
    with replying("mcp", "scrape"):
        assert row_hints(original, record_query=True).endswith(
            "Increase max_chars for more matching rows."
        )
    with notice_budget():
        assert row_hints(original, record_query=True) == original
    with replying("cli", "batch_scrape"):
        csv = page(URL, text=original + cells).model_copy(
            update={"meta": {"table_lookup": "true", "focused_read": "true"}}
        )
        reply = render_batch((csv,), query="test")
        assert "hearth scrape URL --offset 4 --query Q" in reply
        assert cells in reply and original not in reply


@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_collection_and_release_instructions_match_the_named_commands(surface: Surface) -> None:
    response = SearchResponse(query="manual")
    with replying(surface, "evidence"):
        for indexes in (True, False):
            _check(surface, "evidence", _advice(response, (page(URL),), "manual", (), indexes))
    with replying(surface, "batch_scrape"):
        _check(surface, "batch-scrape" if surface == "cli" else "batch_scrape", _note(2, 4))
    with replying(surface, "crawl_status"):
        report = CrawlReport(
            result=CrawlResult(job_id="job", done=True, root=URL, out_dir="docs"),
            scope="/manual",
            outside=2,
        )
        line = next(line for line in render_crawl_report(report).splitlines() if "widens" in line)
        _check(surface, "crawl-status" if surface == "cli" else "crawl_status", line)
    cut = next(
        line
        for line in render_changes(_many(12, 2000), 6000, source=surface).splitlines()
        if line.startswith("Cut to fit")
    )
    _check(surface, "changes", cut)


def test_mcp_batch_retry_and_pdf_continuation_fit_the_original_notice_widths() -> None:
    doc = page(URL, text="A full sentence.")
    with replying("mcp", "batch_scrape"):
        rescue = doc.model_copy(update={"diagnostics": Diagnostics(warnings=("browser_timeout",))})
        note = next(
            line
            for line in render_document(rescue).splitlines()
            if line.startswith("Chrome did not")
        )
        assert "scrape(url, fresh=true)" in note
        assert len(note) <= len(
            "Chrome did not finish this page in time. This is its HTML read over plain HTTP, "
            "not rendered: content that scripts draw may be missing. Call again with fresh=true "
            "to try Chrome again."
        )

        pdf = doc.model_copy(
            update={
                "content_type": "pdf",
                "meta": {"pdf_pages": "63", "pdf_first_page": "1", "pdf_last_page": "50"},
                "diagnostics": Diagnostics(warnings=("pdf_partial",)),
            }
        )
        note = next(
            line for line in render_document(pdf).splitlines() if line.startswith("Partial PDF:")
        )
        assert "scrape(url, first_page=51)" in note
        assert len(note) <= len(
            "Partial PDF: only pages 1-50 of 63 were read; hearth reads at most "
            "50 pages per request. Continue with first_page=51."
        )


def test_literal_hint_options_in_renderers_are_registered_on_their_commands() -> None:
    # Include uncommon validation paths even when the test inputs above do not trigger them.
    renderers = {
        (
            "output/document/__init__ output/document/notes output/document/status "
            "output/document/passages output/reply_text reading/timing output/sections"
        ): "scrape outline",
        (
            "answers/data/reply answers/data/sdmx_json output/table_hints "
            "engine/adapters/official_view"
        ): "scrape outline batch-scrape search evidence",
        "output/batch": "batch-scrape scrape",
        (
            "answers/evidence/compose answers/evidence/pack answers/evidence/pack_views "
            "answers/evidence/reply_notes"
        ): "evidence scrape",
        "search/output search/batch_output search/budget": "search batch-search scrape",
        "output/render": "map batch-scrape crawl",
        "changes/target changes/render changes/latest": "changes scrape",
        "engine/extract/posting/board_line daemon/offer_jobs offers/jobs/contracts": ("offers/job"),
        "daemon/offer_home_check": "offers/home_check",
        "daemon/offer_homes offers/homes/contracts offers/homes/render": (
            "offers/home_rent offers/home_sale"
        ),
        "daemon/offer_products offers/products/query": "offers/product",
        (
            "daemon/offer_car_plan offers/cars/reader offers/cars/render "
            "offers/cars/render_recalls offers/cars/analysis/presentation "
            "offers/cars/history/display offers/cars/history/web_display"
        ): "offers/car_sale offers/car_check offers/car_compare offers/car_model",
        "offers/availability/query offers/availability/arguments": (
            "offers/flight offers/train offers/car_rental"
        ),
    }
    schemas = {t["name"]: t["inputSchema"]["properties"] for t in catalog("all").tools}
    package = Path(__file__).resolve().parents[2] / "src" / "hearth"
    for modules, targets in renderers.items():
        commands = targets.split()
        flags = set().union(*(_help(c.replace("/", " ")) for c in commands))
        params = set().union(*(schemas[c.split("/")[0].replace("-", "_")] for c in commands))
        for module in modules.split():
            tree = ast.parse((package / (module + ".py")).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    assert set(_FLAG.findall(node.value)) <= flags, (module, node.value)
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "arg"
                ):
                    name = node.args[0]
                    if isinstance(name, ast.Constant) and isinstance(name.value, str):
                        assert name.value in params, (module, name.value)
                        with replying("cli", commands[0]):
                            assert set(_FLAG.findall(arg(name.value))) <= flags, (
                                module,
                                name.value,
                            )
