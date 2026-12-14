"""Independent logged-out page and file capture. Captures stay under the private draw home."""

import asyncio
import contextlib
import hashlib
import importlib
import io
import json
import os
import re
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from xml.etree.ElementTree import ParseError

from evals.capability.capture_routes import Routes
from evals.capability.capture_video import video_failure
from evals.capability.network import (
    Network,
    Page,
    PoolError,
    Reject,
    RenderFailed,
    TooManyRequests,
    modified,
)
from evals.capability.network_browser import browser_proxy
from evals.neutral.sample import write_private
from lxml import etree, html
from playwright.async_api import Error, async_playwright

# The render's fetch time in its manifest. A manifest written before it was recorded uses its
# file time; the key is removed before the snapshot is returned.
FETCHED_AT = "_fetched_at"

# How long a render waits for the page to go network-idle before it snapshots anyway. The wait is
# soft: some pages never go idle, and a popup's own loads are not part of the snapshot.
SETTLE_MS = 5_000

# Read the same rendered lines and code a logged-out visitor sees.
SNAPSHOT = """() => {
 const headings = 'h1,h2,h3,h4,h5,h6';
 let heading = '';
 let code = [];
 for (const el of document.querySelectorAll(headings+',pre')) {
   if (!el.getClientRects().length) continue;
   if (el.tagName === 'PRE') code.push([heading, el.innerText]);
   else heading = el.innerText;
 }
 return {title: document.title, heading: document.querySelector('h1')?.innerText || '',
         text: document.body?.innerText || '', code,
         links: Array.from(document.links, a => a.href), url: location.href};
}"""


def plain_text(body: bytes) -> str:
    if not body.strip():
        return ""
    tree = html.fromstring(body)
    for el in tree.xpath("//script|//style|//template"):
        el.drop_tree()
    return " ".join(tree.itertext())


def webpage(
    net: Network, url: str, *, refresh: bool = False, comparison: Page | None = None
) -> dict[str, Any]:
    """Run Chromium in a fresh context and fetch the comparison HTML separately with curl."""
    net.rules.check(url)
    folder = "browser-ua-rendered" if comparison else "rendered"
    path = net.root / folder / hashlib.sha256(url.encode()).hexdigest()
    if refresh:
        path = net.root / "refreshed" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") / path.name
    manifest = path.with_suffix(".json")
    stored: dict[str, Any] | None = (
        json.loads(manifest.read_bytes()) if not refresh and manifest.exists() else None
    )
    # A stored 429 is a pause, not the page: replaying it stalled every resume of the scored
    # draw on one page (2026-12-07), so the page is rendered again under the same key.
    if stored is not None and stored.get("status") != 429:
        net.rules.check(stored["url"])
        stamp = stored.pop(FETCHED_AT, None)
        net.saw(datetime.fromisoformat(stamp) if stamp else modified(manifest))
        return stored
    initial = comparison or net.get(url, cache=not refresh)
    fetched = net.clock()
    with browser_proxy(net.rules) as proxy:
        snap = asyncio.run(_render(net, url, initial, path, proxy, fetched))
    net.saw(fetched)
    return snap


async def _render(
    net: Network, url: str, initial: Page, path: Path, proxy: str, fetched: datetime
) -> dict[str, Any]:
    async with async_playwright() as pw:
        # All browser connections are independent, logged out, and checked by the local proxy.
        browser = await pw.chromium.launch(
            executable_path=os.environ.get("CAPABILITY_CHROMIUM"),
            args=[
                f"--proxy-server={proxy}",
                "--proxy-bypass-list=<-loopback>",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--disable-quic",
            ],
        )
        routes = Routes(net, await browser.new_browser_cdp_session())
        try:
            context = await browser.new_context(service_workers="block", accept_downloads=False)
            await routes.install(context)
            page = await context.new_page()
            nav = await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            with contextlib.suppress(Error):
                await page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
            snap: dict[str, Any] = await page.evaluate(SNAPSHOT)
            if routes.errors:
                raise routes.errors[0]
            net.rules.check(snap["url"])
            snap.update(
                status=nav.status if nav else 0,
                plain_status=initial.status,
                plain=plain_text(initial.body),
                chromium=browser.version,
                suppressed=routes.suppressed,
            )
            write_private(path.with_suffix(".png"), await page.screenshot(timeout=15_000))
            write_private(path.with_suffix(".html"), initial.body)
            write_private(path.with_suffix(".dom.html"), (await page.content()).encode())
            manifest = snap | {FETCHED_AT: fetched.isoformat()}
            write_private(path.with_suffix(".json"), json.dumps(manifest).encode())
            return snap
        except Error as error:
            cause = routes.errors[0] if routes.errors else error
            if isinstance(cause, Reject):
                raise cause from None
            first_line = str(cause).partition("\n")[0]
            raise RenderFailed(f"render failed: {type(cause).__name__}: {first_line}") from cause
        finally:
            await browser.close()


def pdf_text(data: bytes | Path, *, born_digital: bool = False) -> list[str]:
    pdfplumber = importlib.import_module("pdfplumber")
    errors = importlib.import_module("pdfplumber.utils.exceptions")
    miner = importlib.import_module("pdfminer.pdfparser")
    ps = importlib.import_module("pdfminer.psexceptions")
    try:
        with pdfplumber.open(data if isinstance(data, Path) else io.BytesIO(data)) as doc:
            pages = []
            scans = 0
            for page in doc.pages:
                pages.append(page.extract_text() or "")
                # A page-size raster is also present on many OCRed scans with a text layer.
                if born_digital and any(
                    image["width"] * image["height"] >= 0.9 * page.width * page.height
                    for image in page.images
                ):
                    scans += 1
                page.close()
            if born_digital and pages and scans > len(pages) / 2:
                raise Reject("scanned PDF")
            return pages
    except (
        errors.PdfminerException,
        miner.PDFException,
        ps.PSException,
        ValueError,
        KeyError,
        IndexError,
        OverflowError,
    ):
        raise Reject("unreadable PDF") from None


def table(data: bytes, fmt: str, *, size_cap: bool = True) -> tuple[list[str], list[list[str]]]:
    if size_cap and len(data) >= 50_000_000:
        raise Reject("file too large")
    pd = importlib.import_module("pandas")
    excel = importlib.import_module("openpyxl.utils.exceptions")
    try:
        stream = io.BytesIO(data)
        frame = (
            pd.read_excel(stream, engine="openpyxl", header=None, dtype=str, keep_default_na=False)
            if fmt == "xlsx"
            else pd.read_csv(stream, header=None, dtype=str, keep_default_na=False)
        )
    except (
        ValueError,
        UnicodeError,
        OSError,
        KeyError,
        zipfile.BadZipFile,
        ParseError,
        etree.XMLSyntaxError,
        excel.InvalidFileException,
        pd.errors.ParserError,
    ):
        raise Reject("unreadable data file") from None
    if frame.empty:
        raise Reject("empty data file")
    return list(map(str, frame.iloc[0])), frame.iloc[1:].values.tolist()


# yt-dlp's client identity on the player request. Without it YouTube's player API answers
# "Sign in to confirm you're not a bot" to a logged-out request (2026-12-07). Never credentials.
PLAYER_HEADERS = frozenset(
    {
        "content-type",
        "origin",
        "user-agent",
        "x-goog-visitor-id",
        "x-youtube-client-name",
        "x-youtube-client-version",
    }
)


def player_headers(headers: Any) -> dict[str, str]:
    return {str(k): str(v) for k, v in dict(headers).items() if str(k).lower() in PLAYER_HEADERS}


def captions(
    net: Network,
    url: str,
    *,
    refresh: bool = False,
    check_duration: Callable[[Any], int] | None = None,
) -> dict[str, Any]:
    """Only request metadata and one English subtitle file; never call a media downloader."""
    ydl_mod = importlib.import_module("yt_dlp")
    request_mod = importlib.import_module("yt_dlp.networking")
    if urlsplit(url).hostname not in {
        "www.youtube.com",
        "youtube.com",
        "youtu.be",
        "m.youtube.com",
    }:
        raise Reject("not a YouTube link")

    class CaptionsOnly(ydl_mod.YoutubeDL):  # type: ignore[misc, name-defined]
        def urlopen(self, req: Any) -> Any:
            # yt-dlp uses POST for its logged-out player API. Do not pass cookies/credentials.
            parts = urlsplit(req.url)
            if (parts.hostname or "").endswith(".googlevideo.com") or parts.path.startswith(
                ("/videoplayback", "/api/manifest/")
            ):
                raise Reject("media transfer excluded")
            if req.method not in {"GET", "HEAD", "POST"}:
                raise Reject("unsupported video request")
            # Player metadata POSTs are ID lookups; only this API may receive them.
            if req.method == "POST":
                parts = urlsplit(req.url)
                if parts.hostname != "www.youtube.com" or not parts.path.startswith(
                    "/youtubei/v1/"
                ):
                    raise Reject("unsupported video request")
                page = net.post_player(
                    req.url, req.data, player_headers(req.headers), cache=not refresh
                )
            else:
                page = net.get(req.url, cache=not refresh)
            return request_mod.Response(io.BytesIO(page.body), page.url, page.headers, page.status)

    source = urlsplit(url)
    lookup = (
        "https://www.youtube.com/watch?" + urlencode({"v": source.path.strip("/")})
        if source.hostname == "youtu.be"
        else url
    )
    # The watch page and the player reply are cached, so a reply that pauses the draw must not
    # be: a resumed draw would replay the same bot check forever. A rejected video keeps its
    # replies, and a successful read keeps them so a resume reads the same captions.
    with (
        net.held(),
        CaptionsOnly(
            {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "noplaylist": True,
                "extractor_args": {"youtube": {"skip": ["hls", "dash"]}},
                "cachedir": False,
                "logger": _SilentLogger(),
            }
        ) as ydl,
    ):
        try:
            info = ydl.extract_info(lookup, download=False, process=False)
        except ydl_mod.utils.DownloadError as error:
            raise video_failure(error) from None
        if check_duration is not None:
            check_duration(info.get("duration"))
        return _english_captions(net, info, refresh)


def _english_captions(net: Network, info: dict[str, Any], refresh: bool) -> dict[str, Any]:
    tracks = info.get("subtitles") or {}
    auto = info.get("automatic_captions", {})
    for collection in (tracks, auto):
        for lang, formats in sorted(collection.items()):
            if lang.split("-")[0] != "en":
                continue
            for item in formats:
                if item.get("ext") == "json3":
                    data = _caption_track(net, item["url"], refresh)
                    events = [
                        (
                            int(e.get("tStartMs", 0)) / 1000,
                            "".join(seg.get("utf8", "") for seg in e.get("segs", [])),
                        )
                        for e in data.get("events", [])
                        if e.get("segs")
                    ]
                    return {
                        "duration": info.get("duration", 0),
                        "title": info.get("title", ""),
                        "description": info.get("description", ""),
                        "chapters": [c.get("title", "") for c in info.get("chapters") or []],
                        "publisher": info.get("channel") or info.get("uploader") or "",
                        "year": str(info.get("upload_date") or ""),
                        "events": events,
                    }
    raise Reject("no English captions")


# YouTube answers HTTP 429 to a machine-translated caption track (one with tlang) requested soon
# after the player reply, and serves it after a wait of at least 60 s; original tracks are not
# affected (yt-dlp maintainer, issue 13831, 2025-11-23 and 2026-01-06). The wait changes when such
# a track is read, never which video is kept, and a replay reads the cache without waiting.
TRANSLATED_TRACK_WAIT_S = 65.0
_sleep = time.sleep


class TranslatedCaptionRefused(TooManyRequests):
    """YouTube answered HTTP 429 to a machine-translated caption track (pools counts it)."""


def _caption_track(net: Network, url: str, refresh: bool) -> dict[str, Any]:
    translated = "tlang" in parse_qs(urlsplit(url).query)
    if translated and (refresh or not net.has(url)):
        _sleep(TRANSLATED_TRACK_WAIT_S)
    try:
        page = net.get(url, cache=not refresh)
    except TooManyRequests as error:
        if translated:
            raise TranslatedCaptionRefused(
                "translated caption track answered HTTP 429; pause before resuming the same draw"
            ) from error
        raise TooManyRequests(
            "original caption track answered HTTP 429; pause before resuming the same draw"
        ) from error
    try:
        data = page.json() if page.status == 200 else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        # The listed track did not arrive; the held block keeps this reply out of the cache.
        raise PoolError(f"caption track answered HTTP {page.status}; retry with the same seed")
    return data


class _SilentLogger:
    def debug(self, *_: object) -> None:
        pass

    warning = debug
    error = debug


def chunks(text: str) -> list[tuple[int, str]]:
    """Bound text for writers while retaining original offsets, even in a one-line document."""
    return [
        (m.start(), m.group()) for m in re.finditer(r"[^\n]{1,1200}", text) if m.group().strip()
    ]
