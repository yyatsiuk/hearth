"""Native relay routes, reachable only through Hearth's private Unix socket."""

import asyncio

from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError

from hearth.connected_browser import lease
from hearth.connected_browser.lease import Ended
from hearth.connected_browser.protocol import EVENT, MAX_WIRE_BYTES, Event, Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.connected_browser.status import details


async def _event(request: Request) -> Event:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_WIRE_BYTES:
            raise HTTPException(413, "Browser message too large")
    try:
        return await asyncio.to_thread(EVENT.validate_json, body)
    except (ValueError, ValidationError):
        raise HTTPException(400, "Invalid browser message") from None


def _session(request: Request, browser: ConnectedBrowser) -> str:
    session = request.headers.get("X-Hearth-Browser", "")
    try:
        browser.check_session(session)
    except ValueError:
        raise HTTPException(410, "Browser connection ended") from None
    return session


def register(app: FastAPI, browser: ConnectedBrowser) -> None:
    @app.post("/v1/browser/keepalive")
    @app.post("/v1/browser/connect")
    async def connect(request: Request) -> dict[str, str]:
        event = await _event(request)
        if not isinstance(event, Hello):
            raise HTTPException(400, "Expected browser hello")
        automatic = request.url.path.endswith("/keepalive")
        profile = request.headers.get("X-Hearth-Profile-Startup") == "1"
        if automatic:
            valid = await browser.gate.refresh_policy()
            settings = browser.gate.settings
            if not valid or not settings.keepalive_for(profile):
                raise HTTPException(403, "Keepalive requires both opt-ins")
            if lease.cli_paused():
                raise HTTPException(410, "Owner disconnected")
        try:
            session = browser.connect(
                event,
                resumable=request.headers.get("X-Hearth-Resumable") == "1",
                keepalive_profile=profile if automatic else None,
            )
            if not automatic and not event.resume:
                lease.set_cli_pause(False)
            return {"session": session}
        except Ended:
            raise HTTPException(410, "Browser connection ended") from None
        except ValueError:
            raise HTTPException(409, "One browser profile is already connected") from None

    @app.get("/v1/browser/next")
    async def next_command(request: Request) -> dict[str, object]:
        session = _session(request, browser)
        await browser.gate.refresh_policy()
        return await browser.next_command(
            session,
            suggest_sites=request.headers.get("X-Hearth-Site-Suggestions") == "1",
        )

    @app.post("/v1/browser/event")
    async def event(request: Request) -> dict[str, bool]:
        session = _session(request, browser)
        try:
            message = await _event(request)
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
            browser.invalid_event()
            return {"ok": False}
        await browser.event(session, message)
        return {"ok": True}

    @app.get("/v1/browser/status")
    async def status() -> dict[str, object]:
        await browser.gate.refresh_policy()
        return await asyncio.to_thread(details, browser.gate.settings, browser.status())

    @app.post("/v1/browser/disconnect")
    async def disconnect() -> dict[str, bool]:
        lease.set_cli_pause(True)
        await browser.close()
        return {"disconnected": True}

    @app.post("/v1/browser/gone")
    async def gone(request: Request) -> dict[str, bool]:
        _session(request, browser)
        await browser.close(transport_lost=True)
        return {"disconnected": True}
