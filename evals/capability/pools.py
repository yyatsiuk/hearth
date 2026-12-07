"""Resolve an index entry and construct its independently captured evidence."""

import json
import random
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urldefrag, urlsplit, urlunsplit

from evals.capability import capture, capture_manual, overlap, qualify
from evals.capability.network import Network, Page, PoolError, QuotaError, Reject, Rules
from evals.capability.pools_flags import WORDS, has_adapter
from evals.capability.pools_index import Candidate, Index, documentation_link, in_repository, links
from evals.neutral.sample import write_private

type Data = dict[str, Any]


def host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def checked_file(net: Network, url: str, fresh: bool, limit: int = 150_000_000) -> bytes:
    res = net.get(url, cache=not fresh, limit=limit)
    if res.status in (404, 410):
        raise Reject("gone")
    if res.status != 200:
        raise PoolError(f"document returned HTTP {res.status}; verify its logged-out view")
    return res.body


class LiveSource:
    def __init__(self, net: Network, as_of: date | datetime) -> None:
        self.net = net
        self.index = Index(net, as_of)
        self.as_of = self.index.day
        self.pending: Data = {}

    @classmethod
    def open(
        cls, root: Path, as_of: date | datetime, *, private_evals: Path | None = None
    ) -> "LiveSource":
        rules = Rules.read(overlap.load(private_evals or Path.home() / ".hearth/evals"))
        return cls(Network(root, rules), as_of)

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        return self.index.stream(family, rng)

    def check(self, url: str) -> None:
        self.net.rules.check(url)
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
            latest = self.index.api(c.url.rstrip("/") + "/versions/latest")
            if latest.get("status", "").casefold() not in {
                "recommendation",
                "w3c recommendation",
                "rec",
            }:
                raise Reject("not a W3C Recommendation")
            return str(latest["uri"])
        if c.kind.endswith("-detail"):
            page = self.net.get(c.url)
            options = sorted(
                {
                    u
                    for u, _ in links(page)
                    if urlsplit(u).path.lower().endswith(".pdf")
                    or (c.kind == "nist-detail" and "get_pdf.cfm" in urlsplit(u).path.lower())
                }
            )
            if c.kind == "nist-detail":
                options = [
                    u
                    for u in options
                    if host(u) in {"nvlpubs.nist.gov", "tsapps.nist.gov", "www.nist.gov"}
                ]
            else:
                options = [u for u in options if "/assets/" in u and "highlights" not in u.lower()]
            if not options and c.kind == "nist-detail":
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

    def _snap(
        self, url: str, fresh: bool, *, allow_missing: bool = False, comparison: Page | None = None
    ) -> Data:
        try:
            snap = capture.webpage(self.net, url, refresh=fresh, comparison=comparison)
        except QuotaError:
            raise
        except PoolError:
            return capture_manual.observe(self.net.root, url, fresh)
        if not allow_missing and (snap["status"] in (404, 410) or qualify.needs_manual(snap)):
            return capture_manual.observe(self.net.root, url, fresh) | {"plain": snap["plain"]}
        return snap

    def _pdf(self, url: str, n: int, rng: random.Random, recipe: Data, fresh: bool) -> Data:
        file = self.net.pdf(url, fresh)
        with file.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise Reject("not a PDF")
        return qualify.pdf(capture.pdf_text(file, born_digital=True), n, rng, recipe)

    def _capture(  # noqa: PLR0911, PLR0912
        self,
        row: str,
        n: int,
        c: Candidate,
        url: str,
        rng: random.Random,
        recipe: Data,
        fresh: bool,
    ) -> Data:
        if recipe.get("manual_a"):
            return self._manual_a(row, url, rng, recipe, fresh)
        if row == "B6":
            return qualify.releases(
                self._records(c, fresh), c.kind, c.label, self.as_of, rng, recipe
            )
        if row == "B3":
            blob = checked_file(self.net, url, fresh, 50_000_000)
            headers, rows = capture.table(blob, c.kind)
            return qualify.data_file(headers, rows, url, rng, recipe)
        if row == "C2":
            page = self.net.get(url, cache=not fresh)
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
                info = capture.captions(self.net, url, refresh=fresh)
                return qualify.video(info, rng, recipe, enforce_duration=row == "B7")
            except Reject as exc:
                if row == "B7" or str(exc) not in {
                    "no English captions",
                    "no captions in window",
                    "video duration outside range",
                }:
                    raise
            # A sampled video can still have checkable facts in its visible text.
        if row == "B2":
            return self._pdf(url, n, rng, recipe, fresh)
        try:
            page = self.net.get(url, cache=not fresh, browser_ua=row == "B1")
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
            return self._manual_a(row, url, rng, recipe, fresh)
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
                return qualify.visible(
                    row, {"status": 200, "text": "\n".join(pages)}, rng, recipe
                ) | {"page_types": ["pdf"]}
            return self._manual_a(row, url, rng, recipe, fresh)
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
            return qualify.visible(row, {"status": 200, "text": text}, rng, recipe) | {
                "page_types": ["data file"]
            }
        return self._visible(row, c, self._snap(url, fresh), url, rng, recipe, fresh)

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
            snap = capture_manual.observe(self.net.root, url, fresh) | {"plain": snap["plain"]}
        data = qualify.visible(row, snap, rng, recipe)
        if row == "C1":
            data["answer"] = url
        types = ["plain HTML"]
        if qualify.javascript(snap["text"], snap["plain"]):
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
            return self._manual_a(row, url, rng, recipe, fresh)

    def capture(self, row: str, n: int, c: Candidate, rng: random.Random) -> tuple[str, Data]:
        recipe: Data = {}
        url = self._resolve(c, rng, recipe)
        self.check(url)
        if row == "C2":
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
        return url, self._describe(evidence, url)

    def _manual_a(self, row: str, url: str, rng: random.Random, recipe: Data, fresh: bool) -> Data:
        manual = capture_manual.observe(self.net.root, url, fresh)
        recipe["manual_a"] = True
        return qualify.visible(row, manual, rng, recipe) | {
            "title": manual["title"],
            "manual_gold": True,
            "page_types": ["manual browser view"],
        }

    def review_questionless(self, url: str, rng: random.Random) -> Data:
        rec = self.pending
        rec["recipe"] = {}
        return self._describe(self._manual_a(rec["row"], url, rng, rec["recipe"], False), url)

    def _describe(self, evidence: Data, url: str) -> Data:
        return evidence | {
            "adapter": has_adapter(host(url)),
            "valid_as_of": datetime.now(UTC).date().isoformat(),
        }

    def kept(self, task: Data) -> None:
        ident = task["id"]
        if not re.fullmatch(r"[ABC][1-7]-\d+", ident):
            raise ValueError("unsafe task id")
        write_private(
            self.net.root / "recipes" / f"{ident}.json", json.dumps(self.pending).encode()
        )

    def refresh(self, task: Data) -> Data:
        ident = task["id"]
        if not re.fullmatch(r"[ABC][1-7]-\d+", ident):
            raise ValueError("unsafe task id")
        rec = json.loads((self.net.root / "recipes" / f"{ident}.json").read_text())
        if task["row"] != rec["row"] or task["url"] != rec["url"]:
            raise ValueError("frozen task and recipe disagree")
        self.check(rec["url"])
        data = self._evidence(
            rec["row"],
            rec["ordinal"],
            Candidate(*rec["candidate"]),
            rec["url"],
            random.Random(0),  # noqa: S311 - replay only
            rec["recipe"],
            True,
        )
        return self._describe(data, rec["url"])
