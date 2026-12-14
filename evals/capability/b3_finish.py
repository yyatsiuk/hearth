"""Turn one client transcript into the scored record for a benchmark arm."""

import json
from dataclasses import dataclass
from pathlib import Path

from evals.capability import telemetry
from evals.capability.b3_inventory import require_connected
from evals.capability.b3_rivals import RIVALS, require_rival_reads, rival_summary
from evals.capability.b3_telemetry import (
    claude_extra,
    grok_extra,
    grok_run,
    require_auto,
    require_crawl4ai_reads,
)
from evals.capability.commands import ARMS, B3_ARMS, Pins, grok_approval_label
from evals.capability.grok import MODEL_LABEL
from evals.capability.invalid import InvalidRun, client_failure, require_classified
from evals.capability.inventory import MANIFEST, Data, HearthStartupError, assert_catalog
from evals.capability.isolation import SONNET
from evals.capability.playwright_arm import LAUNCH_LABEL
from evals.capability.steps import REQUEST_CAP

_DOCKER = frozenset(name for name in B3_ARMS if name.startswith("cc_"))
_BROWSERS = frozenset({"cc_playwright", "cc_wigolo"})


def failed_arm(tag: str) -> Data:
    return {
        "valid": True,
        "answer": "",
        "call_failed": True,
        "failure_tag": tag,
        "failure_cause": "arm",
        "budget_hit": False,
    }


def check_client_evidence(arm: str, data: Data, cwd: Path, pins: Pins) -> str | None:
    expected_cwd = "/work" if arm == "cc_shell" or arm in _DOCKER else str(cwd)
    actual_cwd = data.pop("cwd", None)
    if arm.startswith("gk_"):
        if isinstance(actual_cwd, str) and actual_cwd != expected_cwd:
            raise InvalidRun("cwd", "client initialization reports a different working directory")
    elif actual_cwd != expected_cwd and (actual_cwd is not None or "catalog" in data):
        raise InvalidRun("cwd", "client initialization reports a different working directory")
    if "catalog" not in data:
        return None
    if arm in ARMS and arm.startswith("cx") and data.get("effort") != pins.effort:
        raise InvalidRun("effort", "Codex inference effort differs from its pin")
    if arm not in json.loads(MANIFEST.read_bytes()):
        data.pop("init_context", None)
        expected = _model(arm, pins)
        if data.get("model") != expected:
            raise InvalidRun("model", "agent model differs from its pin")
        require_connected(arm, data)
        return None
    try:
        assert_catalog(
            arm,
            data["catalog"],
            "\n".join([data.pop("init_context", ""), *(c["tool"] for c in data["calls"])]),
            model=data["model"],
            expected=pins.model if arm.startswith("cx") else SONNET,
        )
    except HearthStartupError as exc:
        return exc.tag
    return None


def _model(arm: str, pins: Pins) -> str:
    if arm.startswith("gk"):
        return MODEL_LABEL
    if arm.startswith("cx"):
        return pins.model
    return SONNET


def _credentials(home: Path, text: str) -> None:
    auth = home / ".codex/auth.json"
    if not auth.is_file():
        return
    tokens = json.loads(auth.read_bytes()).get("tokens", {})
    if any(token and token in text for token in tokens.values() if isinstance(token, str)):
        raise InvalidRun("credential", "credential in client output; run discarded")


def _claude(arm: str, events: list[Data], prompt: str) -> Data:
    try:
        data = telemetry.claude(events, hearth_arm=arm == "cc_hearth")
    except ValueError as exc:
        if "disconnected" in str(exc):
            raise InvalidRun("inventory", "MCP server disconnected", cause="harness") from None
        raise
    if arm in _DOCKER:
        require_auto(events)
        if arm == "cc_crawl4ai":
            require_crawl4ai_reads(events)
        if arm in RIVALS:
            require_rival_reads(events, arm)
        data.update(claude_extra(events, prompt, arm=arm))
        if arm in RIVALS:
            data.update(rival_summary(events, arm))
    return data


@dataclass(frozen=True)
class TranscriptPaths:
    scored: Path
    invalid: Path | None = None


@dataclass(frozen=True)
class Transcript:
    arm: str
    vendor: str
    events: list[Data]
    malformed: bool
    raw: str
    stderr: str
    seconds: float
    cap: bool
    code: int
    path: Path
    pins: Pins
    cwd: Path
    prompt: str
    trace: Path
    home: Path
    tool_cap: bool = False
    # The MCP servers the agent CLI listed as ready; Grok's stream names none.
    servers: tuple[str, ...] | None = None
    invalid_path: Path | None = None


def _record(item: Transcript) -> Data:
    if item.vendor == "grok":
        data = grok_run(item.events)
        approval = grok_approval_label(item.pins)
        data.update(grok_extra(item.events, approval=approval, prompt=item.prompt))
        if item.servers is not None:
            listed = set(data["catalog"]["servers"]) | set(item.servers)
            data["catalog"] = data["catalog"] | {"servers": sorted(listed)}
        if item.tool_cap:
            data["grok_tool_cap"] = True
        return data
    return _claude(item.arm, item.events, item.prompt)


def _started(vendor: str, events: list[Data]) -> bool:
    return any(
        (
            event["type"] == "thread.started"
            if vendor == "gpt"
            else event["type"] == "system" and event.get("subtype") == "init"
        )
        for event in events
    )


def _store(path: Path, events: list[Data], raw: str, malformed: bool, nested: list[Data]) -> None:
    dumped = "".join(json.dumps(event) + "\n" for event in events)
    body = dumped if malformed else raw.rstrip() + "\n"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.touch(mode=0o600)
    path.chmod(0o600)
    path.write_text(body + "".join(json.dumps(event) + "\n" for event in nested), encoding="utf-8")


def _status(data: Data, budget: bool, startup: str | None, tag: str | None) -> Data:
    status: Data = {"valid": True, "call_failed": False, "budget_hit": budget}
    if startup:
        status = failed_arm(startup)
    elif tag and not budget:
        status = failed_arm(tag)
    return {**data, **status}


def _body(item: Transcript) -> tuple[Data, bool, str | None]:
    budget = (
        item.cap
        or item.tool_cap
        or any(event.get("subtype") == "error_max_turns" for event in item.events)
    )
    init = _started(item.vendor, item.events)
    tag = client_failure(
        item.vendor,
        item.events,
        item.code,
        budget,
        stderr=item.stderr if item.vendor != "docker" or init else "",
        hearth_server=item.arm == "cx_hearth",
    )
    if not init and tag == "hearth_mcp_start":
        early = {**telemetry.unavailable_usage(), **failed_arm(tag)}
        early["seconds"] = round(item.seconds, 3)
        return early, True, None
    if not init:
        raise InvalidRun("init", "client did not emit its initialization event")
    if item.vendor == "gpt":
        data = telemetry.scored_codex(item.events, item.trace, failed=bool(tag or item.malformed))
        budget |= (data["turns"] or 0) > REQUEST_CAP
    else:
        data = _record(item)
    return data, budget, tag


def finish(item: Transcript) -> Data:
    """Score events. A disconnected required server is a harness invalid run."""
    try:
        data, budget, tag = _body(item)
    except InvalidRun as exc:
        # Keep the transcript of a voided rival run for review; it is never scored.
        if item.arm in RIVALS and exc.step != "init" and item.invalid_path is not None:
            _store(item.invalid_path, item.events, item.raw, item.malformed, [])
        raise
    if "failure_tag" in data and data.get("calls") == [] and "transcript_path" not in data:
        return data
    if item.arm in _BROWSERS:
        data["browser_launch"] = LAUNCH_LABEL
    startup = check_client_evidence(item.arm, data, item.cwd, item.pins)
    if item.malformed or data["call_failed"]:
        tag = tag or "unclassified"
    raw_nested = data.pop("private_tool_results", [])
    nested = raw_nested if isinstance(raw_nested, list) else []
    if item.vendor == "gpt" and nested:
        _credentials(item.home, "".join(json.dumps(event) for event in nested))
    scored = _status(data, budget, startup, tag)
    try:
        require_classified(scored)
    except InvalidRun:
        if item.invalid_path is not None:
            _store(item.invalid_path, item.events, item.raw, item.malformed, nested)
        raise
    _store(item.path, item.events, item.raw, item.malformed, nested)
    return {**scored, "seconds": round(item.seconds, 3), "transcript_path": str(item.path)}
