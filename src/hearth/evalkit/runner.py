"""Capture once, replay extraction offline, and write inspectable run artifacts."""

import asyncio
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from hearth.config import paths
from hearth.engine import Engine
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.detect.check_window import behind_check
from hearth.engine.direct.client import RawResource, looks_direct
from hearth.engine.direct.public_html_http import read_response
from hearth.engine.direct.resources import from_raw
from hearth.engine.direct.served_html import SOURCE as SERVED
from hearth.engine.direct.served_html import served_reading
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.result import ScrapeResult
from hearth.engine.snapshot.page import PageSnapshot
from hearth.evalkit.cases import Case
from hearth.evalkit.provenance import finish_run
from hearth.evalkit.report import Run
from hearth.evalkit.score import CaseScore, score
from hearth.models import BlockInfo, BrowserTimings, Document, ScrapeOptions, Status
from hearth.request_context import request_scope

# An eval measures hearth itself. Whatever the user's config enables, it must not hand a
# blocked page to the paid fallback: that would spend credits and score someone else's read.
LIVE_OPTIONS = ScrapeOptions(fresh=True, fallback=False)


class OutputMetadata(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: Status = "ok"
    ms: int = 0
    block_kind: str | None = None
    block: BlockInfo | None = None
    error: str | None = None
    execution_failure: str | None = None
    timings: BrowserTimings = BrowserTimings()


def _save_capture(case: Case, result: ScrapeResult, root: Path) -> None:
    snapshots = root / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    doc = result.document
    kind = "document"
    if result.raw:
        kind = "public_http" if doc.meta.get("public_http") == "true" else "raw"
        result.raw.save(root / "raw" / case.id)
    if result.snapshot:
        # A rendered HTTP response can carry both its source and its layout.
        kind = "snapshot"
        result.snapshot.save(snapshots / f"{case.id}.json.zst")
    if result.adapter:
        kind = "adapter"
        result.adapter.save(root / "raw" / case.id)
    (snapshots / f"{case.id}.document.json").write_text(
        doc.model_dump_json(indent=2), encoding="utf-8", newline="\n"
    )
    manifest: dict[str, object] = {"kind": kind, "url": case.url, "fingerprint": case.fingerprint}
    if kind == "snapshot" and doc.meta.get("html_source") == SERVED:
        # The snapshot shows an error screen; the reply was the saved response (served_html).
        manifest["served"] = True
    (snapshots / f"{case.id}.capture.json").write_text(
        json.dumps(manifest), encoding="utf-8", newline="\n"
    )


def _live_options(case: Case, public_html: bool) -> ScrapeOptions:
    if not public_html:
        return LIVE_OPTIONS
    return LIVE_OPTIONS.model_copy(
        update={
            "browser_http": not looks_direct(case.url),
            "browser": "public",
            "browser_recovery": False,
        }
    )


async def capture_cases(
    cases: tuple[Case, ...], root: Path | None = None, *, public_html: bool = False
) -> tuple[Document, ...]:
    root = root or paths().evals
    documents = []
    # Evals are reproducible: a person's stored passes never change what they read.
    async with Engine(passes=None) as engine:
        # Deliberately serial: a small eval must not become a load test for its sources.
        for case in cases:
            with request_scope("eval"):
                result = await engine.scrape_with_artifact(
                    case.url, _live_options(case, public_html)
                )
            await asyncio.to_thread(_save_capture, case, result, root)
            documents.append(result.document)
    return tuple(documents)


def replay(case: Case, root: Path) -> Document:
    directory = root / "snapshots"
    manifest = json.loads((directory / f"{case.id}.capture.json").read_text(encoding="utf-8"))
    if manifest["url"] != case.url:
        raise ValueError(f"Capture URL mismatch for {case.id}")
    saved = Document.model_validate_json(
        (directory / f"{case.id}.document.json").read_text(encoding="utf-8")
    )
    if manifest["kind"] == "snapshot":
        snapshot = PageSnapshot.load(directory / f"{case.id}.json.zst")
        document = behind_check(from_snapshot(snapshot, ScrapeOptions()), snapshot)
        if manifest.get("served"):
            raw = RawResource.load(root / "raw" / case.id)
            document = served_reading(document, raw, ScrapeOptions()) or document
    elif manifest["kind"] == "public_http":
        html_document = read_response(RawResource.load(root / "raw" / case.id), ScrapeOptions())
        if html_document is None:
            raise ValueError("The static HTML reader now requires a rendered snapshot")
        document = html_document
    elif manifest["kind"] == "raw":
        raw_document = from_raw(RawResource.load(root / "raw" / case.id))
        if raw_document is None:
            raise ValueError("HTML capture must include a rendered snapshot")
        document = raw_document
    elif manifest["kind"] == "adapter":
        document = AdapterCapture.load(root / "raw" / case.id).parse(ScrapeOptions())
    else:
        return saved
    return document.model_copy(
        update={
            "diagnostics": document.diagnostics.model_copy(
                update={
                    "egress": saved.diagnostics.egress,
                    "egress_routes": saved.diagnostics.egress_routes,
                }
            )
        }
    )


def _write_output(
    directory: Path, case: Case, doc: Document, failure: str | None = None
) -> CaseScore:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{case.id}.md").write_text(doc.markdown, encoding="utf-8", newline="\n")
    (directory / f"{case.id}.json").write_text(
        OutputMetadata(
            status=doc.status,
            ms=doc.diagnostics.total_ms,
            block=doc.block,
            error=doc.error,
            execution_failure=failure,
            timings=doc.diagnostics,
        ).model_dump_json(),
        encoding="utf-8",
        newline="\n",
    )
    return score(
        case,
        doc.markdown,
        status=doc.status,
        block_kind=doc.block.kind if doc.block else None,
        ms=doc.diagnostics.total_ms,
        timings=doc.diagnostics,
        error=failure or (doc.error if doc.status == "error" and case.expect != "error" else None),
    )


def new_run_dir(root: Path, label: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,80}", label):
        raise ValueError("Run label must contain only letters, numbers, dot, underscore or hyphen")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    return root / "runs" / f"{stamp}-{label}"


def _blocked_capture(case: Case, root: Path) -> Document | None:
    path = root / "snapshots" / f"{case.id}.document.json"
    if not path.exists():
        return None
    document = Document.model_validate_json(path.read_text(encoding="utf-8"))
    if document.url != case.url or document.status not in {"blocked", "login_wall", "consent_wall"}:
        return None
    return document


async def run_cases(
    cases: tuple[Case, ...],
    *,
    offline: bool,
    label: str,
    root: Path | None = None,
    reuse_blocked: bool = False,
    public_html: bool = False,
) -> tuple[Run, Path]:
    root = root or paths().evals
    directory = new_run_dir(root, label)
    results: list[CaseScore] = []
    reused: list[str] = []
    # Evals are reproducible: a person's stored passes never change what they read.
    async with Engine(passes=None) as engine:
        for case in cases:
            start = time.monotonic()
            failure = None
            try:
                if offline:
                    doc = await asyncio.to_thread(replay, case, root)
                elif reuse_blocked and (
                    blocked := await asyncio.to_thread(_blocked_capture, case, root)
                ):
                    doc = blocked
                    reused.append(case.id)
                else:
                    with request_scope("eval"):
                        result = await engine.scrape_with_artifact(
                            case.url, _live_options(case, public_html)
                        )
                    # Keep the exact live inputs for reproducible follow-up offline scoring.
                    await asyncio.to_thread(_save_capture, case, result, root)
                    doc = result.document
            except (OSError, ValueError) as exc:
                failure = f"Capture unavailable: {exc}"
                doc = Document(
                    url=case.url,
                    final_url=case.url,
                    status="error",
                    error=failure,
                    fetched_at=datetime.now(UTC),
                )
            if offline:
                doc = doc.model_copy(
                    update={
                        "diagnostics": doc.diagnostics.model_copy(
                            update={"total_ms": int((time.monotonic() - start) * 1000)}
                        )
                    }
                )
            results.append(
                await asyncio.to_thread(_write_output, directory / "outputs", case, doc, failure)
            )
    run = Run(label=label, results=tuple(results))
    await asyncio.to_thread(run.save, directory)
    await asyncio.to_thread(
        finish_run, directory, cases, offline=offline, label=label, reused_blocked=tuple(reused)
    )
    return run, directory


def score_outputs(cases: tuple[Case, ...], outputs: Path, label: str) -> Run:
    results = []
    for case in cases:
        try:
            markdown = (outputs / f"{case.id}.md").read_text(encoding="utf-8")
            metadata_path = outputs / f"{case.id}.json"
            meta = (
                OutputMetadata.model_validate_json(metadata_path.read_text(encoding="utf-8"))
                if metadata_path.exists()
                else OutputMetadata()
            )
            results.append(
                score(
                    case,
                    markdown,
                    status=meta.status,
                    ms=meta.ms,
                    ms_defined="ms" in meta.model_fields_set,
                    timings=meta.timings,
                    block_kind=meta.block_kind or (meta.block.kind if meta.block else None),
                    error=meta.execution_failure
                    or (meta.error if case.expect != "error" else None),
                )
            )
        except (OSError, ValueError) as exc:
            results.append(
                score(
                    case,
                    "",
                    status="error",
                    error=f"Missing or invalid output: {exc}",
                    ms_defined=False,
                )
            )
    return Run(label=label, results=tuple(results))


def read_run(reference: Path, cases: tuple[Case, ...]) -> Run:
    path = reference / "results.json" if reference.is_dir() else reference
    if path.exists():
        return Run.model_validate_json(path.read_text(encoding="utf-8"))
    if reference.is_dir():
        return score_outputs(cases, reference, reference.name)
    raise ValueError(f"Run or baseline not found: {reference}")
