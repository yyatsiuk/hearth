"""Source-independent eligibility and seeded positions. Recipes refer to places, not answers."""

import random
import re
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlsplit

from evals.capability.capture import chunks, plain_text
from evals.capability.capture_manual import visitor_check
from evals.capability.network import Page, PoolError, Reject

type Data = dict[str, Any]


def runs(text: str) -> list[tuple[str, ...]]:
    words = re.findall(r"\w+", text.casefold())
    return [tuple(words[i : i + 8]) for i in range(len(words) - 7)]


def browser_html(page: Page) -> str:
    """A refusal or an interstitial is not evidence that JavaScript supplied the text."""
    if page.status != 200:
        raise Reject("plain HTML did not return 200", plain_status=page.status)
    mime = page.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if mime not in {"text/html", "application/xhtml+xml"} or not page.body.strip():
        raise Reject("no plain HTML", plain_status=page.status)
    text = plain_text(page.body)
    if visitor_check(page):
        raise Reject("visitor check in plain HTML", plain_status=page.status)
    return text


def shared_runs(rendered: str, plain: str) -> tuple[int, int]:
    """How many of the rendered text's eight-word runs the plain HTML also has, of how many."""
    seen = set(runs(plain))
    seq = runs(rendered)
    return sum(run in seen for run in seq), len(seq)


def javascript(rendered: str, plain: str) -> bool:
    shared, total = shared_runs(rendered, plain)
    return len(rendered) >= 1000 and bool(total) and shared < total / 5


def _ordered(blocks: list[tuple[int, str]], index: int) -> Data:
    order = blocks[index:] + blocks[:index]
    return {
        "blocks": [b for _, b in order],
        "locators": [f"char {i}" for i, _ in order],
        "locator": f"char {order[0][0]}",
    }


def code_fits(code: str) -> bool:
    return 2 <= len(code.splitlines()) <= 40 and 40 <= len(code) <= 2000


def _code(snap: Data, rng: random.Random, recipe: Data) -> Data:
    eligible = [
        (i, h, c) for i, (h, c) in enumerate(snap["code"]) if "pre" in recipe or code_fits(c)
    ]
    if not eligible:
        raise Reject("no qualifying code")
    if "pre" not in recipe:
        idx, heading, code = rng.choice(eligible)
        recipe.update(pre=idx, heading=heading, prefix=code[:30])
    matches = [
        item
        for item in eligible
        if item[1] == recipe["heading"] and item[2].startswith(recipe["prefix"])
    ]
    if len(matches) != 1:
        raise Reject("code locator missing or ambiguous")
    idx, heading, code = matches[0]
    return {
        "blocks": [code],
        "locator": f"pre {idx + 1}",
        "heading": heading,
        "answer": code,
        "question": f"On {snap['url']}, "
        + (f"under heading {heading!r}, " if heading else "")
        + "return the code block "
        f"beginning {code[:30]!r} exactly, in one fenced block.",
    }


def needs_manual(snap: Data) -> bool:
    return bool(
        (
            snap["status"] >= 400
            or re.search(
                r"verify (?:that )?you are human|checking your browser|"
                r"sign in to (?:read|continue)|subscribe to (?:read|continue)",
                snap["text"][:4000],
                re.I,
            )
        )
        and not snap.get("manual_outcome")
    )


# Benchmark 3's R1 block rule: at least half of a block's eight-word runs are missing from the
# plain HTML. A block cut mid-word has up to 14 boundary runs the plain HTML cannot match, so
# "any run missing" admitted server-rendered blocks once the page-wide test was dropped.
BLOCK_JS_SHARE = 0.5


def _javascript_blocks(
    text: str, plain_text: str, blocks: list[tuple[int, str]], recipe: Data
) -> list[tuple[int, str]]:
    plain = set(runs(plain_text))
    if recipe.get("js_rule") == "block":
        # Benchmark 3: a fact the plain HTML does not carry; the rest may be server-rendered.
        if len(text) < 1000:
            raise Reject("short rendered page")
        kept = []
        for i, block in blocks:
            seq = runs(block)
            missing = sum(run not in plain for run in seq)
            if len(seq) >= 8 and missing >= BLOCK_JS_SHARE * len(seq):
                kept.append((i, block))
    else:
        if not javascript(text, plain_text):
            raise Reject("plain HTML contains browser text")
        kept = [(i, b) for i, b in blocks if any(run not in plain for run in runs(b))]
    if not kept:
        raise Reject("no JS-only block")
    return kept


def visible(row: str, snap: Data, rng: random.Random, recipe: Data) -> Data:
    text = snap["text"]
    blocks = chunks(text)
    status = snap["status"]
    if status in {404, 410}:
        raise Reject("gone")
    if snap.get("manual_outcome") == "walled":
        if row not in {"A1", "A2"}:
            raise Reject("ineligible wall")
        return {
            "blocks": [text],
            "walled": True,
            "locator": "logged-out view",
            "cause": snap.get("cause", "wall"),
            "manual_gold": True,
        }
    if needs_manual(snap):
        raise PoolError(
            "logged-out human review required; record the manual capture before resuming"
        )
    if not blocks:
        raise Reject("no visible fact")
    if row == "C1":
        return {"answer": snap["url"], "blocks": [b for _, b in blocks], "locator": "official page"}
    if row == "B5":
        return _code(snap, rng, recipe)
    if row == "B4" and "offset" not in recipe and len(text) < 200_000:
        raise Reject("short page")
    if row == "B1" and "offset" not in recipe:
        blocks = _javascript_blocks(text, snap["plain"], blocks, recipe)
    if "offset" not in recipe:
        recipe["offset"] = rng.randrange(len(text)) if row == "B4" else rng.choice(blocks)[0]
    pos = recipe["offset"]
    index = min(
        range(len(blocks)),
        key=lambda i: max(blocks[i][0] - pos, pos - blocks[i][0] - len(blocks[i][1]) + 1, 0),
    )
    result = _ordered(blocks, index)
    if row == "B4":
        result["position"] = pos
    if row == "B1":
        result["exclude"] = snap["plain"]
        result["context_blocks"] = [b for _, b in chunks(text)]
    return result


def pdf(
    pages: list[str], ordinal: int, rng: random.Random, recipe: Data, *, minimum: int = 20
) -> Data:
    if "page" not in recipe and len(pages) < minimum:
        raise Reject("too few PDF pages")
    if not any(t.strip() for t in pages):
        raise Reject("no embedded text")
    if "page" not in recipe:
        recipe["page"] = rng.randrange(len(pages)) + 1
    num = recipe["page"]
    if num > len(pages):
        raise Reject("page locator missing")
    blocks = chunks(pages[num - 1])
    if not blocks:
        raise Reject("no text on chosen page")
    if "block" not in recipe:
        recipe["block"] = rng.randrange(len(blocks))
    data = _ordered(blocks, min(recipe["block"], len(blocks) - 1))
    loc = [f"page {num}, {s}" for s in data["locators"]]
    return data | {
        "locators": loc,
        "locator": loc[0],
        "page": num,
        "name_page": bool(ordinal % 2),
        "page_types": ["pdf"],
        "context_blocks": [
            f"Page {i}: {part}" for i, text in enumerate(pages, 1) for _, part in chunks(text)
        ],
    }


def headers_fit(headers: list[str]) -> bool:
    return len(headers) >= 2 and all(headers) and len(set(headers)) == len(headers)


def unique_columns(headers: list[str], rows: list[list[str]]) -> list[int]:
    """Columns populated in every row with a different value in each."""
    return [
        i for i in range(len(headers)) if len({r[i] for r in rows if r[i].strip()}) == len(rows)
    ]


def data_file(
    headers: list[str], rows: list[list[str]], url: str, rng: random.Random, recipe: Data
) -> Data:
    if ("key_column" not in recipe and len(rows) < 50) or not headers_fit(headers):
        raise Reject("unsuitable table")
    if "key_column" not in recipe:
        unique = unique_columns(headers, rows)
        if not unique:
            raise Reject("no unique key")
        k = rng.choice(unique)
        c = rng.choice([i for i in range(len(headers)) if i != k])
        rec = rng.choice(rows)
        recipe.update(key_column=headers[k], column=headers[c], value=rec[k])
    if recipe["column"] not in headers or recipe["key_column"] not in headers:
        raise Reject("column locator missing")
    matches = [r for r in rows if r[headers.index(recipe["key_column"])] == recipe["value"]]
    if len(matches) != 1:
        raise Reject("row locator missing")
    answer = matches[0][headers.index(recipe["column"])]
    if not answer.strip() or len(answer) > 300:
        raise Reject("no short cell value")
    locator = f"{recipe['key_column']}={recipe['value']}; {recipe['column']}"
    return {
        "question": f"In {url}, what is column {recipe['column']!r} for the row where "
        f"{recipe['key_column']!r} is {recipe['value']!r}?",
        "answer": answer,
        "blocks": [str(dict(zip(headers, matches[0], strict=True)))],
        "locator": locator,
        "page_types": ["data file"],
    }


def releases(
    records: list[tuple[str, date, str]],
    kind: str,
    project: str,
    as_of: date,
    rng: random.Random,
    recipe: Data,
) -> Data:
    if "start" not in recipe and (
        not records or (kind == "github" and sum(bool(body.strip()) for _, _, body in records) < 10)
    ):
        raise Reject("too few releases")
    fresh_window = "start" not in recipe
    if fresh_window:
        duration = rng.randint(90, 365)
        earliest = min(d for _, d, _ in records)
        available = (as_of - timedelta(days=30) - earliest).days - duration + 1
        if available < 0:
            raise Reject("release history too short")
        start = earliest + timedelta(days=rng.randint(0, available))
        recipe.update(
            start=start.isoformat(), end=(start + timedelta(days=duration - 1)).isoformat()
        )
    in_range = [
        (tag, d, body)
        for tag, d, body in records
        if recipe["start"] <= d.isoformat() <= recipe["end"]
    ]
    if fresh_window and len(in_range) < 3:
        raise Reject("fewer than three releases in window")
    window = f"{recipe['start']} through {recipe['end']} inclusive (UTC)"
    if kind == "pypi":
        question = (
            f"How many versions of {project} were published on PyPI from {window}, "
            "counting pre-releases and yanked versions?"
        )
        answer = str(len(in_range))
    else:
        tokens = {
            tag: set(re.findall(r"(?<!`)`([\w.-]+)`(?!`)", body)) for tag, _, body in in_range
        }
        # Formatting nominates a token; any mention in another release makes it ambiguous.
        candidates = set().union(*tokens.values())
        unique = sorted(
            t
            for t in candidates
            if sum(
                re.search(r"(?<![\w.-])" + re.escape(t) + r"(?![\w.-])", body) is not None
                for _, _, body in in_range
            )
            == 1
        )
        if not unique:
            raise Reject("no unique release token")
        if "token" not in recipe:
            recipe["token"] = rng.choice(unique)
        token = recipe["token"]
        if token not in unique:
            raise Reject("release token missing or ambiguous")
        answer = next(tag for tag, words in tokens.items() if token in words)
        question = (
            f"Which {project} GitHub release from {window} mentions `{token}` "
            "in its notes? Give its tag."
        )
    return {
        "question": question,
        "answer": answer,
        "locator": window,
        "blocks": ["\n".join(f"{tag} {d.isoformat()} {body}" for tag, d, body in in_range)],
    }


def video(info: Data, rng: random.Random, recipe: Data, *, enforce_duration: bool = True) -> Data:
    length = int(info["duration"] or 0)
    if not length or ("second" not in recipe and enforce_duration and not 300 <= length <= 7200):
        raise Reject("video duration outside range")
    if "second" not in recipe:
        recipe["second"] = rng.randrange(max(1, length - 59))
    start = recipe["second"]
    transcript = " ".join(body for t, body in info["events"] if start <= t < start + 60)
    if not transcript.strip():
        raise Reject("no captions in window")
    result = {
        "blocks": [transcript],
        "title": info["title"],
        "start_second": start,
        "exclude": "\n".join([info["title"], info["description"], *info["chapters"]]),
        "locator": f"seconds {start}-{start + 60}",
        "page_types": ["video"],
        "context_blocks": [f"{t:g} seconds: {body}" for t, body in info["events"]],
    }
    if info.get("publisher"):
        result["publisher"] = info["publisher"]
    if info.get("year"):
        result["year"] = info["year"]
    return result


def missing(snap: Data, plain_status: int, plain_url: str) -> Data:
    error = re.search(
        r"\b(?:404|410|not found|page (?:does not|doesn't) exist)\b",
        snap["heading"] + " " + snap["title"] + " " + snap["text"][:500],
        re.I,
    )
    generic = urlsplit(snap["url"]).path.rstrip("/") in {"", "/index.html"}
    plain_generic = urlsplit(plain_url).path.rstrip("/") in {"", "/index.html"}
    if (
        (plain_status in {404, 410} and (error or snap["status"] in {404, 410}))
        or (generic and plain_generic and plain_status == snap["status"] == 200)
        or (error and snap.get("plain_missing"))
    ):
        return {
            "answer": "The requested page does not exist.",
            "cause": "generic redirect" if generic and plain_generic else "not found",
            "locator": "logged-out view",
            "blocks": [f"HTTP {plain_status}; {snap['heading']} {snap['text'][:500]}"],
        }
    raise Reject("missing page unconfirmed")
