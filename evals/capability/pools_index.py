"""Neutral source frames and dated queries. No reader under test participates."""

import csv
import io
import random
import re
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import cached_property
from time import sleep
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urldefrag, urlencode, urljoin, urlsplit

from defusedxml.ElementTree import fromstring
from evals.capability.controls_b3 import frame_family, wall_article
from evals.capability.network import (
    CatalogueUnusable,
    DownloadFailed,
    Network,
    Page,
    Patience,
    PoolError,
    Reject,
)
from evals.capability.qualify_extreme import VIDEO_FRAMES
from evals.capability.scanned_b3 import scanned_candidates
from lxml import html

TRANCO_LOOKBACK_DAYS = 7
OSTI_RECORDS = "https://www.osti.gov/api/v1/records"
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
# Benchmark 2's B4 frame: the first titles of Special:LongPages, articles (namespace 0) only.
WIKIPEDIA_TITLES = 5_000
# Wikimedia's User-Agent policy asks API clients to name themselves and what they do.
WIKIPEDIA_AGENT = (
    "CapabilityBenchmark/1.0 (hearth capability benchmark; lists Special:LongPages once a draw)"
)


@dataclass(frozen=True, order=True)
class Candidate:
    url: str
    kind: str = "page"
    label: str = ""
    # Set on a copy for one capture. Empty for every candidate a frame yields, so
    # shuffling and equality of frame candidates are unchanged.
    frame: str = ""
    title: str = ""
    publisher: str = ""
    year: str = ""
    catalog: bool = False
    # W1's later passes over the retailers with a keep (PROTOCOL-3); 0 for every other draw.
    shop_pass: int = 0


def in_repository(landing: str, link: str) -> bool:
    # Keep the owner and repository as two complete path segments, including on a wiki landing.
    github = {"github.com", "www.github.com"}
    if urlsplit(landing).hostname not in github:
        return True
    repo = unquote(urlsplit(landing).path).strip("/").split("/")[:2]
    path = unquote(urlsplit(link).path).strip("/").split("/")
    return (
        urlsplit(link).hostname in github
        and len(repo) == 2
        and path[:2] == repo
        and not {".", ".."}.intersection(path)
    )


def documentation_link(landing: str, link: str) -> bool:
    return (
        urlsplit(link).scheme in {"http", "https"}
        and urlsplit(link).hostname == urlsplit(landing).hostname
        and urldefrag(landing).url != urldefrag(link).url
        and in_repository(landing, link)
    )


def shuffle(items: list[Candidate], rng: random.Random) -> list[Candidate]:
    items = sorted(set(items))
    rng.shuffle(items)
    return items


def unpublished(page: Page) -> bool:
    """Tranco's answer for a date whose list it has not created yet."""
    try:
        body = page.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("available") is False


def osti_records(page: Page) -> list[Any]:
    """One page of OSTI records; a page that is not a non-empty list stops the draw."""
    records = page.json()
    if not isinstance(records, list):
        raise PoolError("unexpected OSTI index reply; retry with the same seed")
    if not records:
        raise PoolError("index changed during offset sampling; retry with the same seed")
    return records


DISPLAYED = re.compile(r"Displaying\s+([\d,]+)\s*-\s*([\d,]+)\s+of\s+([\d,]+)")


# Benchmark 3's NIST frame is the Special Publication series (the search's ps filter). On
# 2026-12-10, 4 of 20 Special Publications had 100+ pages against about 2 of 73 records from
# the whole search, which is mostly journal articles; benchmark 2 keeps the whole search.
NIST_SPECIAL_PUBLICATIONS = "8681"


def _nist_records(page: Page, series: str | None) -> list[Candidate]:
    """One record per URL, as before T1 used the Special Publication listing's names."""
    records: dict[str, Candidate] = {}
    for anchor in html.fromstring(page.body).xpath("//a[@href]"):
        url = urljoin(page.url, anchor.get("href"))
        parts = urlsplit(url)
        if (
            parts.hostname != "www.nist.gov"
            or not re.fullmatch(r"/publications/[\w-]+/?", parts.path)
            or parts.path.rstrip("/") == "/publications/search"
        ):
            continue
        records.setdefault(url, Candidate(url, "nist-detail"))
        if series != NIST_SPECIAL_PUBLICATIONS or records[url].title:
            continue
        # A year in the title can be the subject year. Use the listing's publication date.
        dates = anchor.xpath(
            'ancestor::article[1]//*[contains(@class, "nist-teaser__date")]//text()'
        )
        title = " ".join("".join(anchor.itertext()).split())
        if title and (year := _year_in(" ".join(dates))):
            records[url] = Candidate(
                url,
                "nist-detail",
                title=title,
                publisher="National Institute of Standards and Technology",
                year=year,
            )
    return list(records.values())


def displayed_last_page(page: Page) -> int | None:
    """The last zero-based page number implied by a "Displaying 1 - 25 of N" results line."""
    found = DISPLAYED.search(" ".join(html.fromstring(page.body).itertext()))
    if not found:
        return None
    low, high, total = (int(g.replace(",", "")) for g in found.groups())
    if low != 1 or high < low or total < high:
        return None
    return (total - 1) // (high - low + 1)


# OSTI's full-text servlet. The record JSON declares no media type for a link (checked
# 2026-12-07: every full-text link on two pages of 140 records was /servlets/purl/<id>, and one
# answered application/pdf), so this path or a .pdf path marks a full-text PDF.
OSTI_FULLTEXT = re.compile(r"/servlets/purl/\d+/?")


def full_text_pdf(link: dict[str, Any]) -> bool:
    """A record's full-text link that is a PDF, by its declared type or else by its URL."""
    declared = link.get("type")
    if isinstance(declared, str) and declared.strip():
        return "pdf" in declared.lower()
    path = urlsplit(str(link.get("href", ""))).path
    return path.lower().endswith(".pdf") or OSTI_FULLTEXT.fullmatch(path) is not None


def _publisher(org: object) -> str:
    if not isinstance(org, dict):
        return ""
    return str(org.get("title") or org.get("name") or "")


def _created_year(value: object) -> str:
    text = str(value or "")
    return text[:4] if len(text) >= 4 and text[:4].isdigit() else ""


def _year_in(text: str) -> str:
    found = re.search(r"\b(1[89]\d{2}|20\d{2})\b", text)
    return found.group(1) if found else ""


def _record_name(record: dict[str, Any]) -> tuple[str, str, str]:
    """Title, publisher and year from an index record. Empty when the record omits them."""
    raw = record.get("title")
    title = raw.strip() if isinstance(raw, str) else ""
    publisher = _publisher(record.get("organization"))
    if not publisher:
        authors = record.get("authors")
        if isinstance(authors, list) and authors and isinstance(authors[0], str):
            publisher = authors[0].strip()
    year = _created_year(record.get("publication_date") or record.get("entry_date"))
    return title, publisher, year


def wikipedia_article(title: str) -> str:
    # The characters MediaWiki's own wfUrlencode leaves unescaped in an article path.
    path = quote(title.replace(" ", "_"), safe=";@$!*(),/~:")
    return f"https://en.wikipedia.org/wiki/{path}"


def links(page: Page) -> list[tuple[str, str]]:
    return [
        (urljoin(page.url, a.get("href")), " ".join(a.itertext()).strip())
        for a in html.fromstring(page.body).xpath("//a[@href]")
    ]


# T1 names a Supreme Court opinion by its slip-opinion row: the opinions' PDFs carry no title or
# author (0 of 40 in the benchmark 3 pilot, 2026-12-11).
SUPREME_COURT = "Supreme Court of the United States"
_SLIP_PDF = re.compile(r"/opinions/\d{2}pdf/[^?#]+\.pdf$", re.I)


def slip_opinions(page: Page) -> list[Candidate]:
    """Each opinion PDF a term's page links to, once, named by its row's case name and the
    year it was decided. A link outside a dated row, or a name two opinions of one year share,
    stays unnamed, so T1 rejects it."""
    named: dict[str, tuple[str, str]] = {}
    for anchor in html.fromstring(page.body).xpath("//a[@href]"):
        url = urljoin(page.url, anchor.get("href"))
        if not _SLIP_PDF.search(url) or url in named:
            continue
        cells = [" ".join(c.itertext()).strip() for c in anchor.xpath("ancestor::tr[1]/td")]
        name = " ".join(" ".join(anchor.itertext()).split())
        named[url] = (name, next(filter(None, map(_decided_year, cells)), ""))
    counts: dict[tuple[str, str], int] = {}
    for key in named.values():
        counts[key] = counts.get(key, 0) + 1
    return [
        Candidate(url, "pdf", title=name, publisher=SUPREME_COURT, year=year)
        if name and year and counts[name, year] == 1
        else Candidate(url, "pdf")
        for url, (name, year) in named.items()
    ]


def _decided_year(cell: str) -> str:
    try:
        return str(datetime.strptime(cell, "%m/%d/%y").year)
    except ValueError:
        return ""


# Seconds before the second and third tries of an index request. data.gov.au timed out at 60 s
# and answered in under a second on the next two requests (2026-12-13); every such timeout
# paused the R4 draw for five minutes.
INDEX_RETRY_WAITS = (10.0, 30.0)


# The R4 frame reads data.gov.au's catalogue a page of datasets at a time. It answered one-record
# requests at deep offsets in 33-70 s and often timed out (2026-12-13); a page costs one such
# request instead of up to CATALOGUE_PAGE. CKAN's default rows_max is 1000.
CATALOGUE_PAGE = 1000
# A page request may wait longer for its first byte than a candidate download (PROTOCOL-3).
CATALOGUE_PATIENCE = Patience(max_transfer_s=900, stall_s=600)
# A page whose catalogue has lost more than this share of the frame is a broken reply, not a
# shrink: at least 9 in 10 of the counted datasets must remain.
CATALOGUE_KEPT = (9, 10)


def dataset_candidate(record: Any, fmt: str, rng: random.Random) -> Candidate | None:
    """One matching download of a CKAN dataset, chosen uniformly, or None if it has none."""
    resources = sorted(
        r["url"] for r in record["resources"] if r.get("format", "").lower() == fmt and r.get("url")
    )
    if not resources:
        return None
    return Candidate(
        rng.choice(resources),
        fmt,
        title=str(record.get("title") or ""),
        publisher=_publisher(record.get("organization")),
        year=_created_year(record.get("metadata_created")),
    )


def _transient(error: Exception) -> bool:
    if isinstance(error, DownloadFailed):
        return True
    return isinstance(error, Reject) and str(error).startswith("transfer failed while online")


class Index:
    def __init__(self, net: Network, as_of: date | datetime) -> None:
        self.net = net
        self.on_archive: Callable[[list[int]], None] | None = None
        self.instant = (
            as_of.astimezone(UTC)
            if isinstance(as_of, datetime)
            else datetime.combine(as_of, time.min, tzinfo=UTC)
        )
        self.day = self.instant.date()

    def source(
        self, url: str, *, expect_json: bool = False, patience: Patience | None = None
    ) -> Page:
        # A refused index reply stops the draw, so it is never cached: the resume asks again.
        # A timed-out or failed transfer is asked twice more first (PROTOCOL-3, 2026-12-13).
        for wait in (*INDEX_RETRY_WAITS, None):
            try:
                with self.net.held():
                    # Only a slow page names its patience; other requests keep get's defaults.
                    page = (
                        self.net.get(url, expect_json=expect_json, patience=patience)
                        if patience
                        else self.net.get(url, expect_json=expect_json)
                    )
                    if page.status != 200:
                        raise PoolError(
                            f"index returned HTTP {page.status}; retry with the same seed"
                        )
                return page
            except (DownloadFailed, Reject) as error:
                if wait is None or not _transient(error):
                    raise
                sleep(wait)
        raise AssertionError("unreachable")

    def api(self, url: str, **query: Any) -> Any:
        return self.source(url + ("?" + urlencode(query) if query else "")).json()

    @cached_property
    def pypi(self) -> list[Candidate]:
        filename = "top-pypi-packages.min.json"
        repo = "hugovk/top-pypi-packages"
        q = self.api(
            f"https://api.github.com/repos/{repo}/commits",
            sha="main",
            path=filename,
            until=self.instant.isoformat(),
            per_page=1,
        )
        if not q:
            raise PoolError("could not locate top-package snapshot at the seed")
        rows = self.api(f"https://raw.githubusercontent.com/{repo}/{q[0]['sha']}/{filename}")[
            "rows"
        ]
        if len(rows) < 1000:
            raise PoolError("incomplete top-package snapshot")
        return [
            Candidate(
                f"https://pypi.org/pypi/{quote(r['project'], safe='')}/json", "docs", r["project"]
            )
            for r in rows[:1000]
        ]

    @cached_property
    def long_videos(self) -> list[Candidate]:
        """Keep all original records for R8 reserve exclusions. shuffle() sorts a copy."""
        days, points = VIDEO_FRAMES["video-long"]
        return self.hn(days, videos=True, points=points)

    def hn(
        self, days: int, videos: bool = False, points: int = 200, *, below: int | None = None
    ) -> list[Candidate]:
        end = int(self.instant.timestamp())
        bounds = [(end - days * 86400, end)]
        band = f"points>={points}" + (f",points<{below}" if below is not None else "")
        result: list[Candidate] = []
        while bounds:
            lo, hi = bounds.pop()
            data = self.api(
                "https://hn.algolia.com/api/v1/search_by_date",
                tags="story",
                numericFilters=f"{band},created_at_i>={lo},created_at_i<{hi}",
                hitsPerPage=1000,
            )
            if data["nbHits"] > len(data["hits"]):
                mid = (lo + hi) // 2
                if mid == lo:
                    raise PoolError("HN index truncated a one-second interval")
                bounds.extend([(lo, mid), (mid, hi)])
                continue
            for item in data["hits"]:
                url = item.get("url") or ""
                host = urlsplit(url).hostname
                if not host or host == "news.ycombinator.com":
                    continue
                if videos and host not in {
                    "youtu.be",
                    "www.youtube.com",
                    "m.youtube.com",
                    "youtube.com",
                }:
                    continue
                kind = "video" if videos else "page"
                title = str(item.get("title") or "") if videos else ""
                year = _created_year(item.get("created_at")) if videos else ""
                result.append(
                    Candidate(
                        url,
                        kind,
                        title=title,
                        publisher="YouTube" if videos else "",
                        year=year,
                    )
                )
        return result

    @cached_property
    def wikipedia(self) -> list[Candidate]:
        """Special:LongPages in the API's order, cut at WIKIPEDIA_TITLES articles.

        Only the rendered page's visible characters qualify a B4 candidate. The wikitext byte
        count the list ranks by filters nothing: templates can render far more text than their
        source bytes, so no byte floor is known never to exclude a qualifying article.
        """
        titles: dict[str, None] = {}
        resume: dict[str, Any] = {}
        while len(titles) < WIKIPEDIA_TITLES:
            query = {
                "action": "query",
                "list": "querypage",
                "qppage": "Longpages",
                "qplimit": 500,
                "format": "json",
            } | resume
            # An error reply is never cached, so a resumed draw asks again.
            with self.net.held():
                page = self.net.get(
                    f"{WIKIPEDIA_API}?{urlencode(query)}", expect_json=True, agent=WIKIPEDIA_AGENT
                )
                data = page.json() if page.status == 200 else {}
                if "query" not in data:  # an error reply carries "error" instead
                    raise PoolError("Wikipedia's long-page list failed; retry with the same seed")
            for item in data["query"]["querypage"]["results"]:
                if item.get("ns") == 0:
                    titles.setdefault(item["title"])
            resume = data.get("continue") or {}
            if not resume:
                break
        return [
            Candidate(
                wikipedia_article(title),
                title=title,
                publisher="Wikipedia",
                year=_year_in(title),
            )
            for title in list(titles)[:WIKIPEDIA_TITLES]
        ]

    @cached_property
    def shared(self) -> list[Candidate]:
        return self.hn(90)

    def tranco_list(self) -> str:
        # Tranco creates the list for day D at about 22:00 UTC on D and answers 404 with
        # {"available": false} until then (checked 2026-12-07), so take the latest list created
        # at or before the draw instant, looking back from the draw day.
        for back in range(TRANCO_LOOKBACK_DAYS):
            day = self.day - timedelta(days=back)
            with self.net.held():
                page = self.net.get(f"https://tranco-list.eu/api/lists/date/{day.isoformat()}")
                if page.status != 200 and not (page.status == 404 and unpublished(page)):
                    raise PoolError(f"index returned HTTP {page.status}; retry with the same seed")
            if page.status == 404:
                continue
            record = page.json()
            created = datetime.fromisoformat(record["created_on"])
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if created <= self.instant:
                return str(record["list_id"])
        raise PoolError(
            f"no Tranco list created in the {TRANCO_LOOKBACK_DAYS} days up to the draw time"
        )

    def tranco(self) -> list[Candidate]:
        list_id = self.tranco_list()
        raw = self.source(f"https://tranco-list.eu/download/{list_id}/full").body
        if zipfile.is_zipfile(io.BytesIO(raw)):
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                raw = archive.read(archive.namelist()[0])
        result: list[Candidate] = []
        for rank, host in csv.reader(io.StringIO(raw.decode())):
            if int(rank) > 5000:
                break
            result.append(Candidate(f"https://{host}/", "tranco"))
        return result

    def github(self) -> list[Candidate]:
        result: list[Candidate] = []
        # Partition the search on star count so the 1,000-result search cap cannot skew it.
        ranges = [(20_000, 50_000_000)]
        while ranges:
            lo, hi = ranges.pop()
            params = {
                "q": f"stars:{lo}..{hi} created:<={self.day}",
                "sort": "stars",
                "order": "desc",
                "per_page": 100,
            }
            url = "https://api.github.com/search/repositories"
            data = self._search(url, **params)
            count = data["total_count"]
            if count > 1000:
                if lo == hi:
                    raise PoolError("GitHub truncated a star-count stratum")
                mid = (lo + hi) // 2
                ranges.extend([(lo, mid), (mid + 1, hi)])
                continue
            for n in range(1, (count + 99) // 100 + 1):
                page = data if n == 1 else self._search(url, **params, page=n)
                result.extend(
                    Candidate(item["html_url"], "github", item["full_name"])
                    for item in page["items"]
                )
        return result

    def _search(self, url: str, **query: Any) -> Any:
        # GitHub marks a search that timed out as incomplete; a cached copy would stop every
        # resume, so the resumed draw searches again.
        with self.net.held():
            data = self.api(url, **query)
            if data.get("incomplete_results"):
                raise PoolError("GitHub returned an incomplete search; retry with the same seed")
        return data

    def rfcs(self, pdf: bool) -> list[Candidate]:
        # Only 1,546 of 9,878 index entries list a PDF, and /rfc/<id>.pdf answered 404 for the
        # unlisted ones checked (2026-12-07), so a frame holds the RFCs published in its format.
        wanted = "PDF" if pdf else "HTML"
        root = fromstring(self.source("https://www.rfc-editor.org/rfc-index.xml").body)
        ids = [
            doc.lower()
            for entry in root.findall(".//{*}rfc-entry")
            if (doc := entry.findtext("{*}doc-id"))
            and wanted in {f.text for f in entry.findall("{*}format/{*}file-format")}
        ]
        return [
            Candidate(
                f"https://www.rfc-editor.org/rfc/{doc}.{'pdf' if pdf else 'html'}",
                "pdf" if pdf else "page",
            )
            for doc in ids
        ]

    def arxiv(self) -> list[Candidate]:
        # The API answers HTTP 500 for any page starting at 10,000 or later (checked 2026-12-07:
        # start=9000 gave 200, start=10000 gave 500 on a 38,878-paper month), so list the
        # 30-day frame one day at a time; a day holds a few thousand submissions. Bounds are
        # minutes but submissions carry seconds ([D2359 TO D2359] matched nothing, [D2359 TO
        # D+1 0000] matched one), so a day runs to the next midnight. A paper submitted exactly
        # at midnight would match two days, so each paper is kept once.
        first = self.day - timedelta(days=30)
        result: list[Candidate] = []
        for n in range((self.day - first).days + 1):
            day = first + timedelta(days=n)
            start = day.strftime("%Y%m%d0000")
            end = (
                self.instant.strftime("%Y%m%d%H%M")
                if day == self.day
                else (day + timedelta(days=1)).strftime("%Y%m%d0000")
            )
            result.extend(self._arxiv_window(start, end))
        return list(dict.fromkeys(result))

    def _arxiv_window(self, start: str, end: str) -> list[Candidate]:
        result: list[Candidate] = []
        offset = 0
        while True:
            if offset >= 10_000:
                raise PoolError("arXiv day window exceeds the API's paging limit")
            query = urlencode(
                {
                    "search_query": f"submittedDate:[{start} TO {end}]",
                    "sortBy": "submittedDate",
                    "sortOrder": "ascending",
                    "start": offset,
                    "max_results": 1000,
                }
            )
            with self.net.held():
                tree = fromstring(self.source(f"https://export.arxiv.org/api/query?{query}").body)
                entries = tree.findall("{*}entry")
                total = int(tree.findtext("{*}totalResults") or 0)
                # An empty page before the window's end is an incomplete reply, not the end of
                # the listing; it is never cached, so the resumed draw asks for it again.
                if not entries and offset < total:
                    raise PoolError("incomplete arXiv index; retry with the same seed")
            for entry in entries:
                ident = entry.findtext("{*}id") or ""
                if "/abs/" not in ident:
                    raise PoolError("unexpected arXiv entry")
                result.append(
                    Candidate("https://arxiv.org/pdf/" + ident.split("/abs/", 1)[1], "pdf")
                )
            offset += len(entries)
            if offset >= total:
                return result

    def index_links(self, kind: str) -> list[Candidate]:
        if kind == "scotus":
            term = self.day.year - (self.day.month < 10)
            urls = [
                f"https://www.supremecourt.gov/opinions/slipopinion/{y % 100:02}"
                for y in (term, term - 1)
            ]
            return [c for idx in urls for c in slip_opinions(self.source(idx))]
        if kind == "w3c":
            out: list[Candidate] = []
            page = "https://api.w3.org/specifications?items=100"
            while page:
                data = self.api(page)
                out.extend(
                    Candidate(entry["href"], "w3c-spec")
                    for entry in data["_links"]["specifications"]
                )
                page = data["_links"].get("next", {}).get("href", "")
            return out
        if kind == "man7":
            idx = self.source("https://man7.org/linux/man-pages/dir_all_alphabetic.html")
            return [
                Candidate(u) for u, _ in links(idx) if re.search(r"/man\d[^/]*/[^/]+\.html$", u)
            ]
        raise ValueError("unknown index")

    def government(
        self, kind: str, rng: random.Random, series: str | None = None
    ) -> Iterator[Candidate]:
        """NIST's publication search, or one publication series of it (its ps filter)."""
        if kind != "nist":
            raise ValueError("unknown index")
        base = "https://www.nist.gov/publications/search"
        scope = {"ps": series} if series else {}
        first = self.source(base + "?" + urlencode(scope) if scope else base)
        nav = links(first)
        has_pager = any("page" in parse_qs(urlsplit(u).query) for u, _ in nav)
        last = [
            int(value)
            for u, label in nav
            if "last" in label.casefold()
            for value in parse_qs(urlsplit(u).query).get("page", [])
            if value.isdecimal()
        ]
        if has_pager and not last and (shown := displayed_last_page(first)) is not None:
            # NIST shows only a Next link; walking ~3,000 pages took hours and NIST reset the
            # connection after about 170 (2026-12-07). Its results line gives the size.
            last = [shown]
        if has_pager and not last:
            # A next-only index with no results line needs all pages to know the frame size.
            previous = first
            n = 0
            while following := [
                u
                for u, t in links(previous)
                if "next" in t.casefold()
                and parse_qs(urlsplit(u).query).get("page") == [str(n + 1)]
            ]:
                previous = self.source(following[0])
                n += 1
            last = [n]
        pages = list(range(max(last, default=0) + 1))
        rng.shuffle(pages)
        for number in pages:
            page = (
                first
                if number == 0
                else self.source(base + "?" + urlencode(scope | {"page": number}))
            )
            yield from shuffle(_nist_records(page, series), rng)

    def osti(self, rng: random.Random) -> Iterator[Candidate]:
        # GAO's CDN answers 403 to every automated client, robots.txt included (checked
        # 2026-12-07), so B2's government reports are OSTI.GOV's DOE technical reports with full
        # text. The API ignores `sort` and `order` turns its reply into XML, so send neither; its
        # default order is stable (one record at page 123,456 on repeated requests, 2026-12-07).
        # Without an Accept header it chose XML for one request and JSON for the next (2026-12-07),
        # so every request asks for JSON and a reply in another format is retried, never cached.
        params = {
            "product_type": "Technical Report",
            "has_fulltext": "true",
            "entry_date_end": (self.day - timedelta(days=1)).strftime("%m/%d/%Y"),
        }

        def at(offset: int) -> str:
            page = params | {"rows": "1", "page": str(offset + 1)}
            return OSTI_RECORDS + "?" + urlencode(page, safe="/", quote_via=quote)

        # A reply that stops the draw is never cached, so the resumed draw asks again. The count
        # comes from the first record's page, which offset 0 reads again from the cache.
        with self.net.held():
            first = self.source(at(0), expect_json=True)
            total = first.headers.get("x-total-count", "")
            if not total.isdecimal():
                raise PoolError("OSTI index gave no record count; retry with the same seed")
            if int(total):
                osti_records(first)
        offsets = list(range(int(total)))
        rng.shuffle(offsets)
        for offset in offsets:
            with self.net.held():
                records = osti_records(self.source(at(offset), expect_json=True))
            # B2 asks for the record's full-text PDF; other full text is not in the frame.
            fulltext = sorted(
                link["href"]
                for link in records[0].get("links", [])
                if link.get("rel") == "fulltext" and link.get("href") and full_text_pdf(link)
            )
            if not fulltext:
                yield Candidate(at(offset), "missing-resource")
                continue
            title, publisher, year = _record_name(records[0])
            yield Candidate(
                rng.choice(fulltext), "pdf", title=title, publisher=publisher, year=year
            )

    def _dataset(
        self, url: str, params: dict[str, str], offset: int, total: int
    ) -> dict[str, Any] | None:
        """The catalogue record at offset, or None when the catalogue has shrunk below it.

        An offset whose one-record reply is cached replays it, so draws journaled before
        2026-12-13 replay byte for byte. Any other offset reads its record from the cached page
        of CATALOGUE_PAGE records that holds it, with the same filter and order.
        """
        single = {"rows": 1, "start": offset}
        if self.net.has(url + "?" + urlencode(params | single)):
            records = self.api(url, **params, **single)["result"]["results"]
            if records:
                return dict(records[0])
            # An empty record at a counted offset stops the draw, so it is never cached, unless
            # the catalogue has since shrunk below that offset: a fresh count (its own URL, kept
            # for replay) then shows the record is gone, and the offset is a missing resource.
            now = self.api(url, **params, rows=0, start=offset)["result"]["count"]
            if offset < now:
                raise PoolError(
                    "catalogue changed during offset sampling; retry with the same seed"
                )
            return None
        first = offset - offset % CATALOGUE_PAGE
        query = urlencode(params | {"rows": CATALOGUE_PAGE, "start": first})
        try:
            page = self.source(url + "?" + query, patience=CATALOGUE_PATIENCE)
        except (DownloadFailed, Reject) as error:
            # Asked three times already (INDEX_RETRY_WAITS). A server error, or a transfer that
            # failed while the internet answered, is the catalogue's: the reserve takes over.
            # A plain transfer failure may be our own network, so it pauses as before.
            if not _transient(error) or str(error).startswith("HTTP transfer failed"):
                raise
            raise CatalogueUnusable(f"catalogue page failed: {error}") from error
        result = page.json()["result"]
        records, now = result["results"], result["count"]
        # A page stands for up to CATALOGUE_PAGE offsets, so it is kept only when a fresh count
        # (its own URL, kept for replay) agrees with the page's own, no more than a tenth of the
        # frame has gone, and the page holds every record its count says it should. data.gov.au
        # once answered a page with a count of 84 and no records for a 5,597-dataset frame
        # (2026-12-13). Anything else stops the draw, and nothing in the block is cached.
        try:
            fresh = self.api(url, **params, rows=0, start=first)["result"]["count"]
        except (DownloadFailed, Reject) as error:
            # The count that checks the page fails the same way the page can (HTTP 504,
            # 2026-12-13): the same rule hands the slot to the reserve.
            if not _transient(error) or str(error).startswith("HTTP transfer failed"):
                raise
            raise CatalogueUnusable(f"catalogue count failed: {error}") from error
        if fresh * CATALOGUE_KEPT[1] < total * CATALOGUE_KEPT[0]:
            raise CatalogueUnusable(f"catalogue holds {fresh} of the frame's {total} datasets")
        if now != fresh or len(records) < min(CATALOGUE_PAGE, now - first):
            raise PoolError("catalogue changed during offset sampling; retry with the same seed")
        # An offset past that count is a dataset deleted since the frame was counted.
        if offset - first < len(records):
            return dict(records[offset - first])
        return None

    def datasets(self, fmt: str, rng: random.Random) -> Iterator[Candidate]:
        # CKAN's resource-format filter scopes the random offset to this format. catalog.data.gov
        # retired its CKAN API in 2026 (all /api/3/action paths answer 404; checked 2026-12-07),
        # so the frame is data.gov.au, a national catalogue that still runs CKAN.
        url = "https://data.gov.au/data/api/3/action/package_search"
        params = {"fq": f'res_format:"{fmt.upper()}"', "sort": "id asc"}
        total = self.api(url, **params, rows=0)["result"]["count"]
        offsets = list(range(total))
        rng.shuffle(offsets)
        for offset in offsets:
            with self.net.held():
                record = self._dataset(url, params, offset, total)
            found = None if record is None else dataset_candidate(record, fmt, rng)
            yield found or Candidate(url + "?" + urlencode({"start": offset}), "missing-resource")

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:  # noqa: PLR0912
        family = frame_family(family)
        listed: dict[str, Callable[[], list[Candidate]]] = {
            "github": self.github,
            "arxiv": self.arxiv,
            "wikipedia": lambda: self.wikipedia,
        }
        if family == "scanned":
            hits = scanned_candidates(self, rng, on_order=self.on_archive)
            yield from (Candidate(hit.url, hit.kind, hit.label) for hit in hits)
            return
        if family in {"nist", "nist-sp"}:
            series = NIST_SPECIAL_PUBLICATIONS if family == "nist-sp" else None
            yield from self.government("nist", rng, series)
            return
        if family == "osti":
            yield from self.osti(rng)
            return
        if family == "tranco":
            yield from shuffle(self.tranco(), rng)
            return
        if family in {"js", "js-primary", "js-web"}:
            # js-web is benchmark 3's: PyPI project pages are server-rendered. In its first
            # scored draw all 30 of 78 candidates from pypi.org were rejected, and two pypi.org
            # 429s paused the draw (2026-12-12).
            pool = self.shared if family == "js-web" else self.shared + self.pypi
            combined = shuffle(pool, rng)
            yield from combined[:1500]
            if family in {"js", "js-web"}:
                yield from shuffle(self.tranco(), rng)
            return
        if family in {"csv", "xlsx"}:
            yield from self.datasets(family, rng)
            return
        if family in {"docs", "pypi"}:
            items = (
                self.pypi
                if family == "docs"
                else [Candidate(p.url, "pypi", p.label) for p in self.pypi]
            )
        elif family in {"shared", "mixed"}:
            items = self.shared if family == "shared" else self.shared + self.pypi
        elif family == "walled":
            # Login and paywall controls: the shared and Tranco pages that are articles on a
            # subscription publisher (controls_b3.WALL_PUBLISHERS says why).
            items = [c for c in self.shared + self.tranco() if wall_article(c.url)]
        elif family == "video-long":
            items = self.long_videos
        elif family in VIDEO_FRAMES:
            days, points = VIDEO_FRAMES[family]
            items = self.hn(days, videos=True, points=points)
        elif family in listed:
            items = listed[family]()
        elif family in {"rfc", "rfc-pdf"}:
            items = self.rfcs(pdf=family == "rfc-pdf")
        else:
            items = self.index_links(family)
        if not items:
            raise PoolError(f"no usable entries in the {family} index; inspect before continuing")
        yield from shuffle(items, rng)
