"""Run the public car offers front over the existing first-attempt research paths."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from hearth.daemon.offer_car_plan import Part, capped_note, plan
from hearth.daemon.offer_car_summary import render_check
from hearth.daemon.offer_history import add_market_flags, history_web
from hearth.daemon.offer_model import model_reply, model_topic
from hearth.daemon.offer_reads import PublicReads as _PublicReads
from hearth.daemon.tool_support import current
from hearth.engine.http_first.rescue import cancel_and_join
from hearth.offers.cars.contracts import (
    CarArgumentError,
    CarQuery,
    Provider,
    Read,
    Report,
    Row,
    _exact_json,
    report_json,
)
from hearth.offers.cars.history.recalls import recall_url
from hearth.offers.cars.history.web import HistoryWeb
from hearth.offers.cars.history_report import history_report
from hearth.offers.cars.reader import PublicReader, argument_error
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.render import render
from hearth.offers.cars.render_summary import summary_reply
from hearth.offers.cars.scheduler import _CALL_DEADLINE_S
from hearth.offers.cars.service import research
from hearth.offers.cars.vin import join_vin
from hearth.tools.reply import Reply, ReplyCall

log = logging.getLogger(__name__)

type Reader = Callable[[CarQuery], Read]
type Execute = Callable[[Part], Awaitable[Report]]


def _vin(report: Report) -> str | None:
    vins = {
        vin
        for row in report.rows
        for c in row.claims
        if c.field == "vin" and (vin := join_vin(str(c.value)))
    }
    return next(iter(vins)) if len(vins) == 1 else None


async def read_part(
    part: Part, reader: Reader, families: tuple[Provider, ...], *, web: HistoryWeb | None = None
) -> Report:
    q = part.query
    if part.resolve_listing:
        seed = q.model_copy(update={"kind": "value", "topic": "price"})
        try:
            subject = await research(seed, reader(seed), families=families)
        except CarArgumentError:
            fair = seed.model_copy(update={"topic": "fair"})
            subject = await research(fair, reader(fair), families=families)
        if not (vin := _vin(subject)):
            if q.topic == "decode":
                return subject
            raise CarArgumentError(f"{part.name} needs a verified VIN from the listing.")
        q = q.model_copy(update={"vin": vin, "urls": None})
    return await research(q, reader(q), families=families, vin_selectors=part.vins, history_web=web)


@dataclass(frozen=True)
class _Outcome:
    report: Report | None = None
    error: str = ""


def _part_finished(unwinding: set[asyncio.Task[object]], task: asyncio.Task[Report]) -> None:
    closing = task in unwinding
    unwinding.discard(task)
    if task.cancelled() or (exc := task.exception()) is None:
        return
    # Report teardown failures even after the reply left. Provider text can be sensitive.
    if closing:
        log.warning(
            "Car offer part %s failed during cleanup (%s)", task.get_name(), type(exc).__name__
        )
    elif not isinstance(exc, CarArgumentError):
        log.warning("Car offer part %s failed (%s)", task.get_name(), type(exc).__name__)


def _outcome(name: str, job: asyncio.Task[Report]) -> _Outcome:
    if not job.done() or job.cancelled():
        return _Outcome(error=f"{name} did not finish before the call deadline.")
    try:
        return _Outcome(report=job.result())
    except CarArgumentError as exc:
        return _Outcome(error=str(exc))
    except Exception:
        return _Outcome(error=f"{name} could not be completed.")


async def collect(
    parts: tuple[Part, ...],
    execute: Execute,
    *,
    budget_s: float,
    unwinding: set[asyncio.Task[object]],
) -> dict[str, _Outcome]:
    async def run(part: Part) -> Report:
        # Invoke the provider inside its task so even an immediate failure stays local.
        return await execute(part)

    jobs = {part.name: asyncio.create_task(run(part), name=part.name) for part in parts}
    finished = partial(_part_finished, unwinding)
    for job in jobs.values():
        job.add_done_callback(finished)
    try:
        _, pending = await asyncio.wait(jobs.values(), timeout=budget_s)
    except BaseException:
        await cancel_and_join(jobs.values())
        raise
    for job in pending:
        if job.cancel():
            unwinding.add(job)
    if pending:
        # The service now owns cleanup. A disconnect during this turn must not cancel it again.
        await asyncio.sleep(0)
    return {name: _outcome(name, job) for name, job in jobs.items()}


def _part_text(part: Part, report: Report) -> str:
    if part.summary_only:
        return summary_reply(report, part.query)
    return render(report, part.query, max_chars=1850)


def _combine(
    parts: tuple[Part, ...], outcomes: dict[str, _Outcome], *, overview: bool, json_output: bool
) -> Reply:
    reports = {
        name: result.report for name, result in outcomes.items() if result.report is not None
    }
    if "History" in reports and "Price" in reports:
        reports["History"] = add_market_flags(reports["History"], reports["Price"])
    notices = tuple(result.error for result in outcomes.values() if result.error)
    if json_output:
        return Reply(
            text=_exact_json(
                {
                    name: reports[name].model_dump(mode="python")
                    if name in reports
                    else {"error": r.error}
                    for name, r in outcomes.items()
                }
            ),
            failed=not any(r.rows for r in reports.values()),
        )
    if overview:
        text = render_check(reports, notices)
    else:
        text = "\n\n".join(
            f"{p.name}\n{_part_text(p, reports[p.name])}"
            if p.name in reports
            else outcomes[p.name].error
            for p in parts
        )
    return Reply(text=text, failed=not any(r.rows for r in reports.values()))


async def car_offers(body: ReplyCall) -> Reply:
    try:
        parts = await asyncio.to_thread(plan, body.arguments)
        families = require_providers()
        call = current.get()
        engine = call.reads.service.engine
        if len(parts) == 1 and model_topic(parts[0].query):
            return await model_reply(
                parts[0].query, engine, families, json_output=body.json_output, view=parts[0].view
            )
        pool = _PublicReads()

        def reader(q: CarQuery) -> Read:
            return pool.wrap(PublicReader(engine, q, families=families))

        exact_overview = (
            engine is not None
            and len(parts) > 1
            and bool(parts[0].query.vin or parts[0].query.urls)
            and any(part.name == "History" for part in parts)
        )
        subject: asyncio.Future[Row | None] = asyncio.get_running_loop().create_future()

        def publish(row: Row | None) -> None:
            if not subject.done():
                subject.set_result(row)

        async def execute(part: Part) -> Report:
            if exact_overview and part.name == "Price":
                seed = await subject
                return await research(
                    part.query,
                    reader(part.query),
                    families=families,
                    subject=seed,
                )
            if part.query.kind == "history" and part.query.topic is None and engine is not None:
                if not exact_overview:
                    return await read_part(part, reader, families, web=history_web(call, pool))
                try:
                    return await history_report(
                        part.query,
                        reader(part.query),
                        families=families,
                        web=history_web(call, pool),
                        on_subject=publish,
                    )
                finally:
                    publish(None)
            return await read_part(part, reader, families)

        outcomes = await collect(
            parts, execute, budget_s=_CALL_DEADLINE_S, unwinding=call.reads.service.unwinding_reads
        )
        if len(parts) == 1:
            part = parts[0]
            item = outcomes[part.name]
            if item.report is None:
                return Reply(text=item.error, tool_error=True)
            text = await (
                asyncio.to_thread(report_json, item.report)
                if body.json_output
                else asyncio.to_thread(render, item.report, part.query)
            )
            if not body.json_output:
                text = capped_note(body.arguments, text)
            if (
                not body.json_output
                and body.arguments.get("kind") == "car_check"
                and part.query.topic == "recalls"
                and (vin := part.query.vin or _vin(item.report))
            ):
                text += (
                    f"\n[Official lookup for this VIN](<{recall_url(vin)}>)"
                    " · repair status unknown."
                )
            return Reply(text=text, failed=not item.report.rows)
    except ValidationError as exc:
        return Reply(text=argument_error(exc), tool_error=True)
    except (ToolError, CarArgumentError) as exc:
        return Reply(text=str(exc), tool_error=True)

    overview = body.arguments["kind"] == "car_check" and body.arguments.get("topic") is None
    return await asyncio.to_thread(
        _combine, parts, outcomes, overview=overview, json_output=body.json_output
    )
