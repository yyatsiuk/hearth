"""Resolve an index entry and construct its independently captured evidence."""

import base64
import hashlib
import importlib
import json
import os
import random
import re
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urldefrag, urlencode, urlsplit, urlunsplit

from evals.capability import (
    capture,
    capture_hard,
    capture_manual,
    data_b3,
    long_pdf_b3,
    overlap,
    qualify,
    qualify_extreme,
    video_b3,
    walled_b3,
)
from evals.capability.capture_video import UNPLAYABLE
from evals.capability.controls_b3 import wall_cause
from evals.capability.design_b3 import (
    DATA_RESERVES,
    OSTI_LONG,
    R8_RESERVE,
    SCOTUS_RESERVE,
    W1_SECOND,
    W3_RESERVE,
)
from evals.capability.find_b3 import DocumentName, SearchHit, dial_for, index_name, pdf_identity
from evals.capability.freeze_b3 import InputFreeze
from evals.capability.network import (
    DownloadFailed,
    Network,
    Page,
    PoolError,
    QuotaError,
    Reject,
    RenderFailed,
    Rules,
    TooManyRequests,
    page_rate_limit,
    rate_limited,
)
from evals.capability.pools_flags import WORDS, has_adapter
from evals.capability.pools_index import Candidate, Index, documentation_link, in_repository, links
from evals.capability.refusing_b3 import SHORT, automated_blocked, gold_text
from evals.capability.scanned_b3 import dial, save_scan
from evals.capability.shops_b3 import (
    BILLIONS_CSV,
    SECOND_KIND,
    PageView,
    SecondRun,
    ShopRun,
    catalog_text,
    choose,
    decode_sitemap,
    second_candidates,
    shop_candidates,
)
from evals.capability.tasks import DIAL_ROW, TASK_ID, VERY_HARD, Tier
from evals.neutral.sample import write_private

type Data = dict[str, Any]


# A1 and A2 caption rejections that leave the page to ordinary Block A qualification. A refused
# video request stays a rejection: it is a harness restriction, not a property of the page.
VISIBLE_FALLBACK = UNPLAYABLE | {
    "no English captions",
    "no captions in window",
    "video duration outside range",
}


def host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


# Refusals that are the candidate's own property unless the reply reports a rate limit.
NOT_PUBLIC = frozenset({401, 403, 451})

# A candidate page's own HTTP 429, from its render or its own plain read, recorded as a pause
# against the candidate (draw_pauses.py). A provider's or index's 429 stays a quota pause.
CANDIDATE_429 = "answered HTTP 429; pause and retry with the same seed"
# Frozen reserves that a full row opens only after its original list ends (PROTOCOL-3).
_RESERVES: dict[str, Callable[[Index, random.Random, InputFreeze], Iterator[Candidate]]] = {
    R8_RESERVE: video_b3.reserve,
    W3_RESERVE: walled_b3.reserve,
    OSTI_LONG: long_pdf_b3.osti_long,
    SCOTUS_RESERVE: long_pdf_b3.scotus_reserve,
    **{name: data_b3.reserve(fmt) for fmt, name in DATA_RESERVES.items()},
}
# Families whose index records carry the document name T1 compares.
_NAMED_FAMILIES = frozenset(
    {
        "nist",
        "nist-sp",
        "osti",
        "scotus",
        "csv",
        "xlsx",
        *DATA_RESERVES.values(),
        "wikipedia",
        "video-long",
        "video",
        "video-730",
    }
)


def candidate_pause(error: QuotaError) -> DownloadFailed:
    """A candidate page's own 429, or its own 403 that carries rate-limit headers.

    network._curl raises QuotaError for that 403 before a Page exists. A provider or
    index request is not read here, so its quota pause is unchanged.
    """
    if not isinstance(error, QuotaError):
        raise TypeError("candidate pause is a quota reply from the page itself")
    return DownloadFailed(f"page {CANDIDATE_429}")


def _pause_if_page(error: QuotaError) -> None:
    if page_rate_limit(error):
        raise candidate_pause(error) from error


def checked_page(net: Network, url: str, fresh: bool, limit: int = 150_000_000) -> Page:
    """A candidate's own record (PyPI or GitHub releases, W3C latest version, NIST record).

    Gone and not public are the candidate's property, so they are rejected and may replay from
    the cache. A rate limit, HTTP 202 or any other refusal pauses the draw and is never cached:
    the resumed draw asks again. The plain HTTP layer has already paused on HTTP 429, a 5xx and
    a 403 whose headers report an exhausted quota (network._curl).
    """
    with net.held():
        res = net.get(url, cache=not fresh, limit=limit)
        if res.status in (404, 410):
            raise Reject("gone")
        if res.status in NOT_PUBLIC:
            if rate_limited(res.headers, res.body):
                raise QuotaError(
                    f"document answered HTTP {res.status} with a rate limit; "
                    "pause before resuming the same draw"
                )
            raise Reject("not public")
        if res.status != 200:
            raise PoolError(f"document returned HTTP {res.status}; retry with the same seed")
    return res


def checked_file(net: Network, url: str, fresh: bool, limit: int = 150_000_000) -> bytes:
    return checked_page(net, url, fresh, limit).body


def data_file(net: Network, url: str, fresh: bool, limit: int = 150_000_000) -> bytes:
    """A B3 file that does not download fails the row's qualification, so it is rejected."""
    res = net.get(url, cache=not fresh, limit=limit)
    if res.status in (404, 410):
        raise Reject("gone")
    if res.status != 200:
        # data.gov.au resources answered 403 or 202 for 8 of 15 drawn CSVs (2026-12-07).
        raise Reject("data file not downloadable", plain_status=res.status)
    return res.body


def _refused(url: str, status: int) -> Data:
    """The automated reader's refusal: its first request, plain HTTP, got the status and no page."""
    return {
        "text": "",
        "status": status,
        "url": url,
        "blocked": True,
        "plain": "",
        "plain_status": status,
    }


# Top-site and shared-link frames include adult sites. No benchmark question is set on one, so a
# host carrying one of these words is rejected before anything is read (PROTOCOL-3, W2).
ADULT_HOST = re.compile(
    r"porn|xxx|xvideo|xnxx|xhamster|hentai|nsfw|onlyfans|chaturbate|stripchat|redtube"
    r"|spankbang|livejasmin|bongacams|camsoda|rule34|brazzers|erome"
    r"|(?:^|[.-])(?:sex|adult|nude|milf|erotic|escort)"
)


class LiveSource:
    # Benchmark 3's W2 rejects a page whose plain HTTP answer is already readable before the
    # Chromium render (PROTOCOL-3, W2). Set by the draw; tests build sources without it.
    w2_plain_first = False

    def __init__(self, net: Network, as_of: date | datetime, *, no_manual: bool = False) -> None:
        self.net = net
        self.no_manual = no_manual
        self.index = Index(net, as_of)
        self.as_of = self.index.day
        self.pending: Data = {}
        # The gold window and the logged-out Chromium reader. Tests replace either.
        self.page_view: Callable[..., PageView] | None = None
        self.chromium: Callable[[str], Data] | None = None
        self.ocr: Callable[[Path], str] | None = None
        self._index_names: list[tuple[str, DocumentName]] = []
        self._shop_kept: dict[str, int] = {"n": 0}
        self._sitemaps: dict[str, str] = {}
        self.shop_report: dict[str, int] = {}
        self.shop_per_retailer = 3
        self.shop_tries_per_retailer: int | None = None
        self.shop_tries_by_host: dict[str, int] = {}
        self.shop_early_leave: int | None = None
        self.shop_early_after = 0
        # Product URLs the W1 journal's first cycle drew; the second cycle skips them. Set by
        # the draw and read only when the second cycle opens.
        self.shop_used: Callable[[], Iterable[str]] = tuple
        # Product URLs of the first cycle's kept W1 questions; read when the later passes open.
        self.shop_first_kept: Callable[[], Iterable[str]] = tuple
        # Benchmark 3: the signed-out capbench-gold window makes the ordinary logged-out
        # observation a person would otherwise make (capture_manual). Set by the draw.
        self.gold_observes = False
        # Benchmark 3's R1: the fact's block must be JavaScript-only; the page need not be.
        self.js_block_rule = False
        # Benchmark 3's scored draw rejects a video whose translated caption track YouTube
        # refuses, instead of pausing 10 minutes for it: the refusal outlasted every pause on
        # 2026-12-12 and the video is replaced from the same seeded stream.
        self.translated_429_rejects = False
        self.r8_duration_first = False
        self.freeze = InputFreeze(net.root / "freeze", read_only=net.cache_only)
        self.index.on_archive = self._archive_order
        # W1's refused sitemaps and its home and category page links, kept for the whole draw.
        # A resume re-read them before (2026-12-12): every stalled sitemap waited 150 s again and
        # every home page was read again in the gold window, so one resume took over 20 minutes,
        # and a page that answered differently could break the journal's replay.
        self._w1_path = net.root / "w1-sources.json"
        self._w1: Data = (
            json.loads(self._w1_path.read_bytes())
            if self._w1_path.is_file()
            else {"refused": [], "links": {}}
        )

    @classmethod
    def open(
        cls,
        root: Path,
        as_of: date | datetime,
        *,
        private_evals: Path | None = None,
        no_manual: bool = False,
        cache_only: bool = False,
    ) -> "LiveSource":
        rules = Rules.read(overlap.load(private_evals or Path.home() / ".hearth/evals"))
        return cls(Network(root, rules, cache_only=cache_only), as_of, no_manual=no_manual)

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        if family == "shop":
            return self._shops(rng)
        if family == W1_SECOND:
            return second_candidates(
                self._sitemap,
                self._sheet(),
                catalog_text(),
                self._blocked,
                rng,
                SecondRun(self._wide_links, self._shop_kept, self.shop_used, self.shop_first_kept),
            )
        if family in _RESERVES:
            # T1's PDF and video slots continue into these too, so reserve names join its
            # uniqueness frame. Other rows never read the frame.
            return self._note_names(_RESERVES[family](self.index, rng, self.freeze))
        found = self.index.stream(family, rng)
        if family not in _NAMED_FAMILIES:
            return found
        return self._note_names(found)

    def _sheet(self) -> str:
        page = self.net.get(BILLIONS_CSV, browser_ua=True)
        if page.status != 200:
            raise PoolError(f"retailer sheet returned HTTP {page.status}")
        self.freeze.add("retailers.csv", page.body)
        return page.body.decode()

    def _shops(self, rng: random.Random) -> Iterator[Candidate]:
        return shop_candidates(
            self._sitemap,
            self._sheet(),
            catalog_text(),
            self._blocked,
            rng,
            ShopRun(
                self._category_links,
                self._shop_kept,
                self.shop_report,
                per_retailer=self.shop_per_retailer,
                tries_per_retailer=self.shop_tries_per_retailer,
                tries_by_host=self.shop_tries_by_host,
                early_leave=self.shop_early_leave,
                early_after=self.shop_early_after,
            ),
        )

    def _keep_w1(self) -> None:
        write_private(self._w1_path, json.dumps(self._w1, sort_keys=True).encode())

    def _sitemap(self, url: str) -> str:
        if url in self._w1["refused"]:
            raise Reject("product sitemap refused")
        try:
            page = self.net.get(url, browser_ua=True)
        except (DownloadFailed, QuotaError):
            self._w1["refused"].append(url)
            self._keep_w1()
            raise
        if page.status != 200:
            raise Reject("product sitemap refused")
        text = decode_sitemap(page.body)
        if url.endswith("robots.txt") or "sitemap" in url:
            self._sitemaps[url] = text
            body = json.dumps(self._sitemaps, sort_keys=True).encode()
            self.freeze.add("sitemaps.json", body)
        return text

    def _category_links(self, where: str) -> list[str]:
        """Links on a retailer's home page (a bare host) or on one of its category pages."""
        if self.page_view is None:
            raise Reject("bench capture is not wired")
        known = self._w1["links"].get(where)
        if known is not None:
            if isinstance(known, str):
                raise Reject(known)
            return list(known)
        if self.net.cache_only:
            raise PoolError("missing cached shop links for draw replay")
        try:
            view = self.page_view(where if where.startswith("https://") else f"https://{where}/")
            if view.visitor_check:
                raise Reject("visitor check")
        except Reject as error:
            self._w1["links"][where] = str(error)
            self._keep_w1()
            raise
        self._w1["links"][where] = list(view.links)
        self._keep_w1()
        return list(view.links)

    def _wide_links(self, where: str) -> list[str]:
        """W1's second-cycle read of a home or category page: up to 400 links, content first,
        following a redirect. Kept under its own key so the first cycle's reads stay as drawn."""
        if self.page_view is None:
            raise Reject("bench capture is not wired")
        cache = self._w1.setdefault("wide", {})
        known = cache.get(where)
        if known is not None:
            if isinstance(known, str):
                raise Reject(known)
            return list(known)
        if self.net.cache_only:
            raise PoolError("missing cached wide shop links for draw replay")
        try:
            url = where if where.startswith("https://") else f"https://{where}/"
            view = self.page_view(url, follow=True, wide=True)
            if view.visitor_check:
                raise Reject("visitor check")
        except Reject as error:
            cache[where] = str(error)
            self._keep_w1()
            raise
        cache[where] = list(view.links)
        self._keep_w1()
        return list(view.links)

    def _blocked(self, host: str) -> bool:
        try:
            self.net.rules.check(f"https://{host}/")
        except Reject:
            return True
        return False

    def _note_names(self, found: Iterator[Candidate]) -> Iterator[Candidate]:
        for candidate in found:
            self._remember(candidate)
            yield candidate

    def _remember(self, candidate: Candidate) -> None:
        if candidate.title and candidate.publisher and len(candidate.year) == 4:
            name = DocumentName(candidate.title, candidate.publisher, candidate.year)
            self._index_names.append((candidate.url, name))

    def frame_names(self, url: str) -> list[DocumentName]:
        """Names of other index records already seen. The candidate itself is left out."""
        return [name for seen, name in self._index_names if seen != url]

    def _archive_order(self, order: list[int]) -> None:
        self.freeze.add("archive-order.json", json.dumps(order).encode())

    def _shop_page(self, candidate: Candidate, url: str, rng: random.Random, recipe: Data) -> Data:
        if self.page_view is None:
            raise Reject("bench capture is not wired")
        # A second-cycle page is read, and refreshed, with the wide extractor it was drawn by.
        wide = candidate.kind == SECOND_KIND
        view = self.page_view(url, wide=True) if wide else self.page_view(url)
        if view.visitor_check:
            raise Reject("visitor check")
        chosen = choose(view, rng, label=recipe.get("spec_label"))
        recipe["spec_label"] = chosen.label
        data: Data = {
            "blocks": [chosen.value],
            "question": chosen.question,
            "answer": chosen.value,
            "price_question": chosen.price_question,
            "locator": f"spec {chosen.label}",
            "catalog_host": candidate.catalog,
        }
        if chosen.price_available:
            data["price_gold"] = chosen.price
        else:
            data["price_unavailable"] = True
        return data

    def _refusing(self, url: str, rng: random.Random, recipe: Data, *, fresh: bool = False) -> Data:
        # The transport tests admit a page at draw time. Recheck only the frozen gold.
        if not fresh and self.w2_plain_first and self._plain_reads(url):
            raise Reject("plain HTTP reads the page")
        if not fresh:
            try:
                snap = self._automated(url)
            except QuotaError as error:
                # A 429, or a 403 with rate-limit headers, to the automated reader's first
                # request is the page refusing it, not our quota. Any other quota still pauses.
                if not page_rate_limit(error):
                    raise
                snap = _refused(url, 429 if isinstance(error, TooManyRequests) else 403)
            except DownloadFailed as error:
                # So is a server error: on 2026-12-12 Tranco pages answered the automated
                # reader 503 and 567 while a person could read them. A stalled transfer or a
                # failed render still pauses the draw.
                code = re.match(r"HTTP (5\d\d);", str(error))
                if code is None:
                    raise
                snap = _refused(url, int(code.group(1)))
            rendered = str(snap.get("text") or "")
            status = int(snap.get("status", 200))
            if not snap.get("blocked") and not automated_blocked(rendered, status):
                raise Reject("not a visitor check")
        if self.page_view is None:
            raise Reject("bench capture is not wired")
        text = gold_text(self.page_view(url))
        data = qualify.visible("W2", {"text": text, "status": 200}, rng, recipe)
        data["page_types"] = ["visitor check"]
        if fresh:
            return data
        plain = snap.get("plain")
        if not isinstance(plain, str):
            raise DownloadFailed("missing plain HTTP comparison")
        # As in R1, even one shared eight-word run reveals page text. Check short pages too.
        whole = " ".join(text.casefold().split())
        for reader, body in (("Chromium", rendered), ("plain HTTP", plain)):
            if whole in " ".join(body.casefold().split()) or qualify.shared_runs(text, body)[0]:
                raise Reject(f"{reader} shares page text", plain_status=snap.get("plain_status"))
        outcomes = {
            "chromium_status": status,
            "chromium_chars": len(rendered),
            "plain_status": snap.get("plain_status"),
            "plain_chars": len(plain),
        }
        recipe.update(outcomes)
        # The answer is chosen later. The writer's literal-answer check sees both full texts.
        exclude = "\n".join(" ".join(s.split()) for s in (rendered, plain, snap.get("title", "")))
        return data | outcomes | {"exclude": exclude}

    def _plain_reads(self, url: str) -> bool:
        """True when plain HTTP shows a readable page with no check. The render's curl request
        reuses this cached response, so a page that passes costs no second fetch."""
        try:
            page = self.net.get(url)
        except (QuotaError, DownloadFailed):
            return False
        if page.status != 200 or capture_manual.visitor_check(page):
            return False
        # A short answer may be a script shell whose check comes after JavaScript runs.
        return len(capture.plain_text(page.body).strip()) >= SHORT

    def _automated(self, url: str) -> Data:
        try:
            if self.chromium is not None:
                return self.chromium(url)
            if importlib.util.find_spec("playwright") is None:
                raise PoolError("W2 needs Playwright Chromium and this environment has none")
            return capture.webpage(self.net, url)
        except RenderFailed as error:
            raise DownloadFailed("Chromium render failed; retry with the same seed") from error

    def check(self, url: str) -> None:
        self.net.rules.check(url)
        if ADULT_HOST.search(urlsplit(url).hostname or ""):
            raise Reject("adult site")
        if any(
            k.casefold()
            in {"api_key", "apikey", "access_token", "token", "signature", "x-amz-signature"}
            for k, _ in parse_qsl(urlsplit(url).query)
        ):
            raise Reject("ineligible address")

    def headings(self, url: str) -> dict[str, str]:
        snap = capture.webpage(self.net, url)
        return {k: snap[k] for k in ("title", "heading")}

    def _documentation(self, c: Candidate, rng: random.Random, recipe: Data) -> str:
        data = json.loads(checked_file(self.net, c.url, False))["info"]
        sites = {k.casefold(): v for k, v in (data.get("project_urls") or {}).items() if v}
        landing = sites.get("documentation") or sites.get("homepage") or data.get("home_page")
        if not landing:
            raise Reject("no documentation link")
        snap = self._snap(landing, False)
        if not in_repository(landing, snap["url"]):
            raise Reject("landing left package repository")
        options = sorted(
            {urldefrag(u).url for u in snap["links"] if documentation_link(snap["url"], u)}
        )
        if not options:
            if host(snap["url"]) in {"github.com", "www.github.com"}:
                raise Reject("no link in package repository")
            raise Reject("no same-site link")
        if not sites.get("documentation") and host(snap["url"]) in {
            "github.com",
            "www.github.com",
        }:
            recipe["github_homepage_fallback"] = True
        return str(rng.choice(options))

    def _resolve(self, c: Candidate, rng: random.Random, recipe: Data) -> str:
        self.check(c.url)
        if c.kind == "missing-resource":
            raise Reject("no matching resource in dataset")
        if c.kind == "docs":
            return self._documentation(c, rng, recipe)
        if c.kind == "w3c-spec":
            # A specification without a latest version is gone, not an index failure.
            latest = checked_page(self.net, c.url.rstrip("/") + "/versions/latest", False).json()
            if latest.get("status", "").casefold() not in {
                "recommendation",
                "w3c recommendation",
                "rec",
            }:
                raise Reject("not a W3C Recommendation")
            return str(latest["uri"])
        if c.kind == "nist-detail":
            # A refused record page says nothing about the publication; only gone rejects it.
            page = checked_page(self.net, c.url, False)
            options = sorted(
                {
                    u
                    for u, _ in links(page)
                    if urlsplit(u).path.lower().endswith(".pdf")
                    or "get_pdf.cfm" in urlsplit(u).path.lower()
                }
            )
            options = [
                u
                for u in options
                if host(u) in {"nvlpubs.nist.gov", "tsapps.nist.gov", "www.nist.gov"}
            ]
            if not options:
                options = sorted(
                    {
                        u
                        for u, _ in links(page)
                        if host(u) == "doi.org" and urlsplit(u).path.lower().startswith("/10.6028/")
                    }
                )
            if not options:
                raise Reject("no indexed PDF")
            return str(rng.choice(options))
        if c.kind == "pypi":
            return f"https://pypi.org/project/{quote(c.label, safe='')}/"
        return c.url

    def _records(self, c: Candidate, fresh: bool) -> list[tuple[str, date, str]]:
        if c.kind == "pypi":
            data = json.loads(checked_file(self.net, c.url, fresh))
            result = []
            for ver, files in data["releases"].items():
                days = [
                    f["upload_time_iso_8601"][:10] for f in files if f.get("upload_time_iso_8601")
                ]
                if days:
                    result.append((ver, date.fromisoformat(min(days)), ""))
            return result
        result = []
        n = 1
        while True:
            repo = quote(c.label, safe="/")
            api = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={n}"
            records = json.loads(checked_file(self.net, api, fresh))
            for item in records:
                if not item.get("draft") and item.get("published_at"):
                    result.append(
                        (
                            item["tag_name"],
                            date.fromisoformat(item["published_at"][:10]),
                            item.get("body") or "",
                        )
                    )
            if len(records) < 100:
                return result
            n += 1

    def _observe(self, url: str, fresh: bool, reason: str) -> Data:
        return capture_manual.observe(
            self.net.root, url, fresh, reason=reason, no_manual=self.no_manual, seen=self.net.saw
        )

    def _gold_observation(self, url: str) -> Data:
        """A readable observation from the gold window; a wall, check or blank page rejects.

        Only for a rendered page whose text cannot show it needs JavaScript (suppressed
        requests) or is empty: in the first scored draw 75 of 120 R1 candidates were rejected
        only because no person could observe them under --no-manual (2026-12-12).
        """
        view = self.page_view(url)  # type: ignore[misc]
        text = gold_text(view)
        self.net.saw(datetime.now(UTC))
        return {
            "url": url,
            "title": view.title,
            "heading": "",
            "text": text,
            "links": list(view.links),
            "code": [],
            "status": 200,
            "plain": "",
            "manual_outcome": "readable",
            "cause": "",
        }

    def _snap(
        self, url: str, fresh: bool, *, allow_missing: bool = False, comparison: Page | None = None
    ) -> Data:
        try:
            snap = capture.webpage(self.net, url, refresh=fresh, comparison=comparison)
        except QuotaError as error:
            # webpage's plain request is this page. A 429 or a 403 with rate-limit headers
            # is the page's own reply, counted in draw_pauses, not a provider quota pause.
            _pause_if_page(error)
            raise
        except PoolError as error:
            return self._observe(url, fresh, str(error))
        if snap["status"] == 429:
            # A quota pause is never counted, so a page that kept answering 429 halted the
            # draw (2026-12-07); its own failed download is rejected after a bounded wait.
            raise DownloadFailed(f"render {CANDIDATE_429}")
        if not allow_missing and qualify.needs_manual(snap):
            reason = (
                f"render returned HTTP {snap['status']}"
                if snap["status"] >= 400
                else "possible wall in rendered text"
            )
            return self._observe(url, fresh, reason) | {"plain": snap["plain"]}
        return snap

    def _scanned(self, url: str, fresh: bool) -> Data:
        file = self.net.pdf(url, fresh)
        with file.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise Reject("not a PDF")
        pages = capture.pdf_text(file, born_digital=False)
        reason = dial(pages)
        if reason:
            raise Reject(reason)
        folder = self.net.root / "scans" / hashlib.sha256(url.encode()).hexdigest()
        image, _ = save_scan(file, folder, self.ocr)
        # Pending rechecks must keep these exact pixels even if a later capture replaces
        # page.png. Only the page number and locator go into the public task.
        return {
            "page": 1,
            "locator": "page 1",
            "page_png": base64.b64encode(image.read_bytes()).decode("ascii"),
            "exclude": "\n".join(pages),
        }

    def _wall(self, url: str, fresh: bool) -> Data:
        """A W3 login or paywall. A visitor check is rejected so it can be drawn for W2."""
        try:
            snap = self._snap(url, fresh, allow_missing=True)
        except DownloadFailed as error:
            # Subscription publishers answer the plain read with HTTP 429 more often than not
            # (nytimes.com, 2026-12-12). The plain read is only a shortcut here, so a rate-limited
            # one goes straight to the person's view instead of pausing the whole draw.
            if self.page_view is None or CANDIDATE_429 not in str(error):
                raise
            snap = {"text": "", "title": ""}
        text = str(snap["text"])
        cause = wall_cause(text)
        if cause is None and self.page_view is not None:
            # Paywalls are drawn by the page's script, so a plain read rarely shows one. A
            # person's logged-out view decides (FT and The Economist on 2026-12-12).
            view = self.page_view(url, follow=True)
            if view.visitor_check:
                raise Reject("visitor check")
            text = view.text
            cause = wall_cause(text)
        if cause is None:
            raise Reject("not a login or paywall")
        text = text[:2000] or cause
        return {
            "blocks": [text],
            "walled": True,
            "cause": cause,
            "locator": "logged-out view",
            "title": snap.get("title", ""),
            "page_types": ["logged-out view"],
        }

    def _pdf(self, url: str, n: int, rng: random.Random, recipe: Data, fresh: bool) -> Data:
        file = self.net.pdf(url, fresh)
        with file.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise Reject("not a PDF")
        if not qualify_extreme.very_hard(recipe):
            data = qualify.pdf(capture.pdf_text(file, born_digital=True), n, rng, recipe)
        else:
            if "page" not in recipe:
                # Most PDFs are far below the very hard length; count pages before reading text.
                qualify_extreme.enough_pages(capture_hard.pdf_pages(file))
            data = qualify_extreme.pdf(capture.pdf_text(file, born_digital=True), n, rng, recipe)
        if recipe.get("named"):
            data = index_name(data, pdf_identity(file))
        return data

    def _captions(self, url: str, fresh: bool, *, minimum: int | None = None) -> dict[str, Any]:
        check = (
            partial(qualify_extreme.video_length, minimum=minimum) if minimum is not None else None
        )
        try:
            return capture.captions(self.net, url, refresh=fresh, check_duration=check)
        except capture.TranslatedCaptionRefused as error:
            if self.translated_429_rejects:
                raise Reject("translated caption track refused (HTTP 429)") from error
            # Amended during the scored draw (PROTOCOL.md item 5): YouTube refuses a
            # machine-translated track while it serves original tracks, so the refusal is the
            # video's own failed download, rejected after a bounded wait like a page's 429.
            raise DownloadFailed(f"translated caption track {CANDIDATE_429}") from error

    def _capture(  # noqa: PLR0911, PLR0912, PLR0915
        self,
        row: str,
        n: int,
        c: Candidate,
        url: str,
        rng: random.Random,
        recipe: Data,
        fresh: bool,
    ) -> Data:
        dial = recipe.get("dial")
        # Only the full draw's new R8 captures use the amendment. T1 also maps to B7.
        if (
            row == "R8"
            and dial == "B7"
            and self.r8_duration_first
            and not fresh
            and "second" not in recipe
        ):
            minimum = qualify_extreme.R8_MIN_SECONDS
            info = self._captions(url, fresh, minimum=minimum)
            return qualify_extreme.video(info, rng, recipe, minimum=minimum)
        if isinstance(dial, str) and dial != row:
            return self._capture(dial, n, c, url, rng, recipe, fresh)
        if row == "R3":
            return self._scanned(url, fresh) | {"title": c.label}
        if row == "W3":
            return self._wall(url, fresh)
        if row == "W1":
            return self._shop_page(c, url, rng, recipe)
        if row == "W2":
            return self._refusing(url, rng, recipe, fresh=fresh)
        if recipe.get("manual_a"):
            return self._manual_a(row, url, rng, recipe, fresh, reason="recheck manual gold")
        if row == "B6":
            releases = (
                qualify_extreme.releases if qualify_extreme.very_hard(recipe) else qualify.releases
            )
            return releases(self._records(c, fresh), c.kind, c.label, self.as_of, rng, recipe)
        if row == "B3":
            return self._table(c, url, rng, recipe, fresh)
        if row == "C2":
            try:
                page = self.net.get(url, cache=not fresh)
            except QuotaError as error:
                _pause_if_page(error)
                raise
            snap = self._snap(url, fresh, allow_missing=True)
            snap["plain_missing"] = bool(
                re.search(r"not found|\b404\b|\b410\b", snap["plain"][:600], re.I)
            )
            data = qualify.missing(snap, page.status, page.url)
            return data | {
                "question": f"Read {url} and tell me what it says about {recipe['topic']}."
            }
        video = host(url) in {"youtu.be", "www.youtube.com", "youtube.com", "m.youtube.com"}
        if row == "B7" or (row in {"A1", "A2"} and video):
            try:
                info = self._captions(url, fresh)
                if row == "B7" and qualify_extreme.very_hard(recipe):
                    return qualify_extreme.video(info, rng, recipe)
                return qualify.video(info, rng, recipe, enforce_duration=row == "B7")
            except Reject as exc:
                if row == "B7" or str(exc) not in VISIBLE_FALLBACK:
                    raise
            # A sampled video can still have checkable facts in its visible text. Block A keeps
            # videos and walls (PROTOCOL.md:33), so a video YouTube will not play is judged there
            # by its visible page: wall detection, missing-page handling or manual observation.
        if row == "B2":
            return self._pdf(url, n, rng, recipe, fresh)
        try:
            page = self.net.get(url, cache=not fresh, browser_ua=row == "B1")
        except QuotaError as error:
            # The page's own 429, and its own 403 with rate-limit headers, count against it
            # before Block A's manual branch. Any other quota stays a provider pause.
            _pause_if_page(error)
            raise
        except (Reject, PoolError) as error:
            if (
                row not in {"A1", "A2"}
                or isinstance(error, QuotaError)
                or (
                    isinstance(error, Reject)
                    and str(error) not in {"unresolved address", "file too large"}
                )
            ):
                raise
            return self._manual_a(row, url, rng, recipe, fresh, reason=str(error))
        if c.kind == "docs" and not in_repository(url, page.url):
            raise Reject("selected page left package repository")
        if row == "B1":
            plain = qualify.browser_html(page)
            try:
                snap = self._snap(url, fresh, comparison=page)
                evidence = self._visible(row, c, snap | {"plain": plain}, url, rng, recipe, fresh)
            except Reject as error:
                raise Reject(str(error), plain_status=page.status) from error
            return evidence | {"plain_status": page.status}
        if page.status in (404, 410) and row not in {"A1", "A2"}:
            raise Reject("gone")
        if page.body.startswith(b"%PDF"):
            if row not in {"A1", "A2"}:
                raise Reject("not an HTML page")
            pages = capture.pdf_text(page.body)
            if any(t.strip() for t in pages):
                return self._file_text(row, url, "\n".join(pages), "pdf", rng, recipe, fresh)
            return self._manual_a(
                row, url, rng, recipe, fresh, reason="PDF has no extractable text"
            )
        mime = page.headers.get("content-type", "").lower()
        if row in {"A1", "A2"} and (
            "csv" in mime
            or "spreadsheet" in mime
            or urlsplit(url).path.lower().endswith((".xlsx", ".csv"))
        ):
            fmt = (
                "xlsx"
                if ("spreadsheet" in mime or urlsplit(url).path.lower().endswith(".xlsx"))
                else "csv"
            )
            headers, rows = capture.table(page.body, fmt, size_cap=False)
            text = "\n".join(str(dict(zip(headers, r, strict=True))) for r in rows)
            return self._file_text(row, url, text, "data file", rng, recipe, fresh)
        return self._visible(row, c, self._snap(url, fresh), url, rng, recipe, fresh)

    def _table(self, c: Candidate, url: str, rng: random.Random, recipe: Data, fresh: bool) -> Data:
        blob = data_file(self.net, url, fresh, 50_000_000)
        # A cell frozen on a named sheet is rechecked there; others read the first sheet.
        if "sheet" in recipe or qualify_extreme.very_hard(recipe):
            return qualify_extreme.data_file(blob, c.kind, url, rng, recipe)
        headers, rows = capture.table(blob, c.kind)
        return qualify.data_file(headers, rows, url, rng, recipe)

    def _file_text(
        self,
        row: str,
        url: str,
        text: str,
        kind: str,
        rng: random.Random,
        recipe: Data,
        fresh: bool,
    ) -> Data:
        snap = {"status": 200, "text": text}
        if qualify.needs_manual(snap):
            return self._manual_a(
                row, url, rng, recipe, fresh, reason="possible wall in document text"
            )
        return qualify.visible(row, snap, rng, recipe) | {"page_types": [kind]}

    def _visible(
        self,
        row: str,
        c: Candidate,
        snap: Data,
        url: str,
        rng: random.Random,
        recipe: Data,
        fresh: bool,
    ) -> Data:
        if c.kind == "docs" and not in_repository(url, snap["url"]):
            raise Reject("rendered page left package repository")
        needs_review = (
            row in {"A1", "A2", "B1"}
            and not snap.get("manual_outcome")
            and (
                not snap["text"].strip()
                or (
                    row == "B1"
                    and snap.get("suppressed")
                    and not qualify.javascript(snap["text"], snap["plain"])
                )
            )
        )
        if needs_review:
            reason = (
                "empty rendered text"
                if not snap["text"].strip()
                else "suppressed requests and no qualifying JavaScript text"
            )
            observed = (
                self._gold_observation(url)
                if self.gold_observes and self.page_view is not None
                else self._observe(url, fresh, reason)
            )
            snap = observed | {"plain": snap["plain"]}
        visible = qualify_extreme.visible if qualify_extreme.very_hard(recipe) else qualify.visible
        data = visible(row, snap, rng, recipe)
        if row == "C1":
            data["answer"] = url
        types = ["plain HTML"]
        if qualify.javascript(snap["text"], snap["plain"]) or recipe.get("js_rule") == "block":
            types = ["needs JavaScript"]
        if len(snap["text"]) >= 200_000:
            types.append("long")
        return {
            "title": snap["title"],
            "heading": snap["heading"],
            "library": c.label,
            "page_types": types,
            "manual_gold": bool(snap.get("manual_outcome")),
            "_suppressed": snap.get("suppressed", 0),
        } | data

    def _evidence(
        self,
        row: str,
        n: int,
        c: Candidate,
        url: str,
        rng: random.Random,
        recipe: Data,
        fresh: bool,
    ) -> Data:
        try:
            return self._capture(row, n, c, url, rng, recipe, fresh)
        except Reject as error:
            if row not in {"A1", "A2"} or str(error) not in {
                "unreadable PDF",
                "unreadable data file",
                "empty data file",
            }:
                raise
            return self._manual_a(row, url, rng, recipe, fresh, reason=str(error))

    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: Tier | None = None
    ) -> tuple[str, Data]:
        # A very hard recipe carries its tier, so a recheck reads the frozen locator the same way.
        recipe: Data = {"tier": tier} if tier else {}
        if row in DIAL_ROW:
            # The public row is R1; the recipe's dial is the benchmark 2 row the
            # very hard rules key on. A recheck reads this frozen dial.
            recipe["dial"] = DIAL_ROW[row]
            recipe["tier"] = VERY_HARD
            if self.js_block_rule and DIAL_ROW[row] == "B1":
                recipe["js_rule"] = "block"
        if row == "W3" and c.frame == "missing":
            recipe["dial"] = "C2"
        if row == "T1":
            recipe["dial"] = dial_for(c.kind)
            recipe["tier"] = VERY_HARD
            recipe["named"] = True
        url = self._resolve(c, rng, recipe)
        self.check(url)
        if row == "C2" or recipe.get("dial") == "C2":
            snap = self._snap(url, False)
            topic = snap.get("heading") or snap.get("title")
            if not topic:
                raise Reject("no topic on original")
            recipe["topic"] = topic
            parts = urlsplit(url)
            folder = parts.path.rstrip("/").rpartition("/")[0]
            suffix = f"{rng.choice(WORDS)}-{rng.choice(WORDS)}-{rng.randrange(65536):04x}"
            url = urlunsplit((parts.scheme, parts.netloc, f"{folder}/{suffix}", "", ""))
            self.check(url)
        with self.net.observing() as seen:
            evidence = self._evidence(row, n, c, url, rng, recipe, False)
        self.pending = {
            "row": row,
            "ordinal": n,
            "url": url,
            "candidate": [c.url, c.kind, c.label],
            "recipe": recipe,
        }
        if recipe.get("github_homepage_fallback"):
            evidence["github_homepage_fallback"] = True
        if recipe.get("tier"):
            evidence["tier"] = recipe["tier"]
        if row == "T1" and isinstance(recipe.get("dial"), str):
            evidence["source_row"] = recipe["dial"]
        return url, self._describe(evidence, url, seen)

    def _manual_a(
        self, row: str, url: str, rng: random.Random, recipe: Data, fresh: bool, *, reason: str
    ) -> Data:
        manual = self._observe(url, fresh, reason)
        recipe["manual_a"] = True
        return qualify.visible(row, manual, rng, recipe) | {
            "title": manual["title"],
            "manual_gold": True,
            "page_types": ["manual browser view"],
        }

    def review_questionless(self, url: str, rng: random.Random) -> Data:
        rec = self.pending
        rec["recipe"] = {}
        with self.net.observing() as seen:
            manual = self._manual_a(
                rec["row"],
                url,
                rng,
                rec["recipe"],
                False,
                reason="no checkable fact after requests were suppressed",
            )
        return self._describe(manual, url, seen)

    def _describe(self, evidence: Data, url: str, seen: list[datetime]) -> Data:
        # The evidence is valid as of the day it was observed: the latest fetch time of the
        # replies, renders, files and manual observations it was read from. A draw resumed on a
        # later day replays them from the cache and so dates the task as before; a recheck
        # fetches afresh and so carries the recheck's own day.
        observed = max(seen, default=None) or self.net.clock()
        return evidence | {
            "adapter": has_adapter(host(url)),
            "valid_as_of": observed.astimezone(UTC).date().isoformat(),
        }

    def search(self, query: str) -> list[SearchHit]:
        """One request. A failure pauses the draw; it is not a rejected document."""
        base = os.environ.get("CAPABILITY_SEARCH", "http://127.0.0.1:8081/search")
        page = self.net.get(f"{base}?{urlencode({'q': query, 'format': 'json'})}", expect_json=True)
        if page.status != 200:
            raise PoolError("name search failed; retry with the same seed")
        body = page.json()
        results = body.get("results") if isinstance(body, dict) else None
        if not isinstance(results, list):
            raise PoolError("name search returned no result list; retry with the same seed")
        return [
            SearchHit(str(item.get("title") or ""), str(item.get("url") or ""))
            for item in results
            if isinstance(item, dict)
        ]

    def kept(self, task: Data) -> None:
        ident = task["id"]
        if not re.fullmatch(TASK_ID, ident):
            raise ValueError("unsafe task id")
        write_private(
            self.net.root / "recipes" / f"{ident}.json", json.dumps(self.pending).encode()
        )
        self.count_kept(task)

    def count_kept(self, task: Data) -> None:
        """Advance the shop stream without replacing a journaled task's capture recipe."""
        if task.get("row") == "W1":
            self._shop_kept["n"] += 1

    def refresh(self, task: Data) -> Data:
        ident = task["id"]
        if not re.fullmatch(TASK_ID, ident):
            raise ValueError("unsafe task id")
        rec = json.loads((self.net.root / "recipes" / f"{ident}.json").read_text())
        if task["row"] != rec["row"] or task["url"] != rec["url"]:
            raise ValueError("frozen task and recipe disagree")
        if rec["row"] == "W1" and "spec_label" not in rec["recipe"]:
            # Older recipes kept the label only in the frozen task's locator.
            rec["recipe"]["spec_label"] = task["locator"].removeprefix("spec ")
        self.check(rec["url"])
        with self.net.observing() as seen:
            data = self._evidence(
                rec["row"],
                rec["ordinal"],
                Candidate(*rec["candidate"]),
                rec["url"],
                random.Random(0),  # noqa: S311 - replay only
                rec["recipe"],
                True,
            )
        return self._describe(data, rec["url"], seen)
