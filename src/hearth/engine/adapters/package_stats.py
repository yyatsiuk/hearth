"""Small optional registry companions. A failed metric must leave the release readable."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote, urlsplit

import httpx
from pydantic import BaseModel, Field

from hearth.config import hearth_home
from hearth.config.private_database import private_database
from hearth.engine.adapters.research_data import PackageSearch
from hearth.engine.adapters.research_urls import NPM_SEARCH
from hearth.engine.direct.client import RawResource
from hearth.policy.gate import PolicyGate
from hearth.request_context import current_job

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext

log = logging.getLogger(__name__)


class _Count(BaseModel):
    last_week: int = Field(ge=0, strict=True)


class PyCount(BaseModel):
    package: str
    data: _Count


class NpmCount(BaseModel):
    package: str
    downloads: int = Field(ge=0, strict=True)
    start: date
    end: date


def npm_week(resources: tuple[RawResource, ...], name: str) -> str | None:
    raw = next((r for r in resources if urlsplit(r.url).netloc == "api.npmjs.org"), None)
    if raw:
        try:
            result = NpmCount.model_validate_json(raw.body)
            if result.package == name and result.end - result.start == timedelta(days=6):
                return (
                    f"Weekly downloads: {result.downloads} "
                    f"([{result.start} to {result.end}]({raw.url}))"
                )
        except ValueError:
            log.info("Invalid weekly download count for %s", name)
    return None


def project_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.lower())


async def npm_downloads(ctx: FetchContext, endpoint: str) -> None:
    if current_job.get() == "crawl":
        return
    name = quote(unquote(urlsplit(endpoint).path[1:]), safe="@")
    url = "https://api.npmjs.org/downloads/point/last-week/" + name
    try:
        async with ctx.companion_budget(2.5, reserve_s=0.25):
            await ctx.fetch(url, one_hop=True, max_bytes=4096)
    except (httpx.HTTPError, ValueError, OSError) as exc:
        log.info("npm download period unavailable for %s: %s", name, type(exc).__name__)


def _daily(url: str, body: bytes | None = None) -> tuple[float, bytes] | None:
    # Reserve the daily read across aliases, simultaneous jobs and daemon restarts.
    path = private_database(hearth_home() / "package-stats.sqlite3")
    with closing(sqlite3.connect(path, timeout=0.3)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS daily (url TEXT PRIMARY KEY, stamp REAL, body BLOB)")
        if body is not None:
            db.execute("UPDATE daily SET body=? WHERE url=?", (body, url))
            return None
        now = time.time()
        db.execute("DELETE FROM daily WHERE stamp<=?", (now - 86400,))
        row = db.execute("SELECT stamp,body FROM daily WHERE url=?", (url,)).fetchone()
        if row is not None:
            return float(row[0]), bytes(row[1])
        db.execute("INSERT INTO daily VALUES(?,?,?)", (url, now, b""))
    return None


async def companion(ctx: FetchContext, ecosystem: str, endpoint: str) -> None:
    """Enrich on-demand research reads only, within a small part of the remaining deadline."""
    name = (
        unquote(urlsplit(endpoint).path.strip("/"))
        if ecosystem == "npm"
        else endpoint.split("/")[-2]
    )
    if ecosystem == "pypi":
        name = project_name(name)
    url = (
        NPM_SEARCH + "text=" + quote(name, safe="") + "&size=8"
        if ecosystem == "npm"
        else f"https://pypistats.org/api/packages/{quote(name, safe='')}/recent?period=week"
    )
    if current_job.get() == "crawl" or not (await ctx.gate.allows(url)).allowed:
        return
    try:
        if ecosystem == "pypi":
            # The publisher requests one check per day per package.
            previous = await asyncio.to_thread(_daily, url)
            if previous:
                stamp, body = previous
                if body:
                    ctx.resources.append(
                        RawResource(url, url, 200, {}, body, datetime.fromtimestamp(stamp, UTC))
                    )
                return
        if isinstance(ctx.gate, PolicyGate):
            ctx.gate.set_service_floor(url, 1.0)
        async with ctx.companion_budget(4.0, reserve_s=0.25):
            raw = await ctx.fetch(url, one_hop=True, max_bytes=131072)
        if ecosystem == "pypi":
            count = PyCount.model_validate_json(raw.body)
            if project_name(count.package) != name:
                raise ValueError("PyPI Stats returned a different project")
            await asyncio.to_thread(_daily, url, raw.body)
        else:
            PackageSearch.model_validate_json(raw.body)
    except (httpx.HTTPError, ValueError, OSError, sqlite3.Error) as exc:
        log.info("Package statistics unavailable for %s: %s", name, type(exc).__name__)
