"""Run the public car offers front over the existing first-attempt research paths."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from hearth.cars.contracts import CarQuery, Provider, ReadTarget, Report, _exact_json, report_json
from hearth.cars.reader import PublicReader, argument_error
from hearth.cars.registry import require_providers
from hearth.cars.render import render
from hearth.cars.service import (
    _CALL_DEADLINE_S,
    _SPACING_S,
    CarArgumentError,
    Read,
    _host,
    research,
    wall_status,
)
from hearth.cars.vin import join_vin
from hearth.daemon.offer_car_plan import Part, plan
from hearth.daemon.offer_car_summary import render_check
from hearth.daemon.reply_protocol import Reply, ReplyCall
from hearth.daemon.tool_support import current
from hearth.models import Document

type Reader = Callable[[CarQuery], Read]
type Execute = Callable[[Part], Awaitable[Report]]


@dataclass
class _PublicReads:
    # Parts share admission, refusal and pacing across their internal queues.
    slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))
    hosts: dict[str, asyncio.Lock] = field(default_factory=dict)
    stopped: dict[str, Document] = field(default_factory=dict)
    started: dict[str, float] = field(default_factory=dict)
    shared: dict[ReadTarget, Document] = field(default_factory=dict)

    async def read(self, read: Read, target: ReadTarget) -> Document:
        host = _host(target)
        share = target.source == "vpic" or target.role == "subject"
        async with self.hosts.setdefault(host, asyncio.Lock()):
            if target in self.shared:
                return self.shared[target]
            if prior := self.stopped.get(host) or self.stopped.get(target.source):
                return Document(
                    url=target.url,
                    final_url=target.url,
                    status="blocked",
                    error="Publisher already refused a read.",
                    fetched_at=prior.fetched_at,
                )
            loop = asyncio.get_running_loop()
            wait = self.started.get(host, 0) + _SPACING_S - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            async with self.slots:
                self.started[host] = loop.time()
                doc = await read(target)
            if wall_status(doc):
                self.stopped[host] = doc
                self.stopped[target.source] = doc
            if share:
                self.shared[target] = doc
            return doc

    def wrap(self, read: Read) -> Read:
        async def admitted(target: ReadTarget) -> Document:
            return await self.read(read, target)

        return admitted


def _vin(report: Report) -> str | None:
    vins = {
        vin
        for row in report.rows
        for c in row.claims
        if c.field == "vin" and (vin := join_vin(str(c.value)))
    }
    return next(iter(vins)) if len(vins) == 1 else None


async def read_part(part: Part, reader: Reader, families: tuple[Provider, ...]) -> Report:
    q = part.query
    if part.resolve_listing:
        seed = q.model_copy(update={"kind": "value", "topic": "price"})
        subject = await research(seed, reader(seed), families=families)
        if not (vin := _vin(subject)):
            if q.topic == "decode":
                return subject
            raise CarArgumentError(f"{part.name} needs a verified VIN from the listing.")
        q = q.model_copy(update={"vin": vin, "urls": None})
    return await research(q, reader(q), families=families, vin_selectors=part.vins)


@dataclass(frozen=True)
class _Outcome:
    report: Report | None = None
    error: str = ""


async def _execute(part: Part, execute: Execute) -> _Outcome:
    try:
        return _Outcome(report=await execute(part))
    except CarArgumentError as exc:
        return _Outcome(error=str(exc))


async def collect(
    parts: tuple[Part, ...], execute: Execute, *, budget_s: float
) -> dict[str, _Outcome]:
    async with asyncio.TaskGroup() as group:
        jobs = {p.name: group.create_task(_execute(p, execute)) for p in parts}
        _, pending = await asyncio.wait(jobs.values(), timeout=budget_s)
        for job in pending:
            job.cancel()
    return {
        name: _Outcome(error=f"{name} did not finish before the call deadline.")
        if job in pending
        else job.result()
        for name, job in jobs.items()
    }


def _combine(
    parts: tuple[Part, ...], outcomes: dict[str, _Outcome], *, overview: bool, json_output: bool
) -> Reply:
    reports = {
        name: result.report for name, result in outcomes.items() if result.report is not None
    }
    notices = tuple(result.error for result in outcomes.values() if result.error)
    if json_output:
        return Reply(
            text=_exact_json(
                {
                    name: r.report.model_dump(mode="python") if r.report else {"error": r.error}
                    for name, r in outcomes.items()
                }
            ),
            failed=not any(r.rows for r in reports.values()),
        )
    if overview:
        text = render_check(reports, notices)
    else:
        text = "\n\n".join(
            f"{p.name}\n{render(reports[p.name], p.query, max_chars=1850)}"
            if p.name in reports
            else outcomes[p.name].error
            for p in parts
        )
    return Reply(text=text, failed=not any(r.rows for r in reports.values()))


async def car_offers(body: ReplyCall) -> Reply:
    try:
        parts = await asyncio.to_thread(plan, body.arguments)
        if not parts:
            return Reply(
                text=f"{body.arguments['topic']} is not available in this build.", failed=True
            )
        families = require_providers()
        engine = current.get().reads.service.engine
        pool = _PublicReads() if len(parts) > 1 else None

        def reader(q: CarQuery) -> Read:
            read = PublicReader(engine, q, families=families)
            return pool.wrap(read) if pool else read

        async def execute(part: Part) -> Report:
            return await read_part(part, reader, families)

        outcomes = await collect(parts, execute, budget_s=_CALL_DEADLINE_S)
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
            return Reply(text=text, failed=not item.report.rows)
    except ValidationError as exc:
        return Reply(text=argument_error(exc), tool_error=True)
    except (ToolError, CarArgumentError) as exc:
        return Reply(text=str(exc), tool_error=True)

    overview = body.arguments["kind"] == "car_check" and body.arguments.get("topic") is None
    return await asyncio.to_thread(
        _combine, parts, outcomes, overview=overview, json_output=body.json_output
    )
