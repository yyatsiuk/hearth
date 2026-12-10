"""Logged-out manual observations. No response from a previous refresh certifies this one."""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.capability.capture import plain_text
from evals.capability.network import Page, PoolError, Reject
from evals.capability.overlap import key
from evals.neutral.sample import write_private

UNAVAILABLE = "manual observation unavailable: "


class ObservationPending(PoolError):
    """A page waits for a person's ordinary logged-out observation under `manual/`."""


def _public_reason(reason: str) -> str:
    # Chromium errors may echo a URL or page text. Only publish the operation and error code.
    if not reason.startswith("render failed: "):
        return reason
    match = re.match(
        r"render failed: (?:[A-Za-z]+)?Error(?:: [A-Za-z]+\.[A-Za-z_]+)?"
        r"(?:: (?:Timeout \d+ms exceeded\.|net::ERR_[A-Z0-9_]+))?",
        reason,
    )
    return match[0] if match else "render failed"


def visitor_check(page: Page) -> bool:
    """A logged-out browser is on an interstitial. Same signals as qualify.browser_html."""
    text = plain_text(page.body) if page.body else ""
    return bool(
        page.headers.get("cf-mitigated", "").lower() == "challenge"
        or re.search(rb"/cdn-cgi/challenge-platform/", page.body[:8000], re.I)
        or re.search(
            r"verify (?:that |you.re )?(?:you are )?(?:a )?human|checking your browser|"
            r"enable javascript and cookies to continue|just a moment\s*(?:\.{3}|…)",
            text[:2000],
            re.I,
        )
    )


def observe(
    root: Path,
    url: str,
    fresh: bool,
    *,
    reason: str = "ordinary logged-out review required",
    no_manual: bool = False,
    seen: Callable[[datetime], None] = lambda _when: None,
) -> dict[str, Any]:
    """The person's observation; `seen` receives its capture time, the evidence's own date."""
    folder = root / "manual"
    ident = key(url).hex()
    response = folder / (ident + (".refresh.json" if fresh else ".json"))
    request = response.with_suffix(".pending.json")
    if no_manual and not (request.is_file() and response.is_file()):
        raise Reject(UNAVAILABLE + _public_reason(reason))
    req = (
        json.loads(request.read_text())
        if request.exists()
        else {"url": url, "requested_at": datetime.now(UTC).isoformat(), "response": response.name}
    )
    # Preserve the original timestamp when resuming a pending request from an older draw.
    if "reason" not in req:
        req["reason"] = reason
        write_private(request, json.dumps(req).encode())
    if not response.is_file():
        raise ObservationPending(
            "ordinary logged-out observation required; see private manual/*.pending.json"
        )
    record = json.loads(response.read_text())
    stamp = datetime.fromisoformat(record["captured_at"])
    now = datetime.now(UTC)
    if (
        stamp.tzinfo is None
        or stamp > now
        or stamp < datetime.fromisoformat(req["requested_at"])
        or record["url"] != url
        or record["outcome"] not in {"readable", "walled", "gone", "no_fact", "visitor_check"}
        or not isinstance(record.get("text"), str)
    ):
        raise ValueError("invalid or stale manual observation")
    seen(stamp)
    if fresh:
        archive = response.with_suffix("." + stamp.strftime("%Y%m%d%H%M%S%f") + ".json")
        response.rename(archive)
        request.unlink()
    if record["outcome"] == "visitor_check" or (
        record["outcome"] == "walled" and record.get("cause") == "visitor check"
    ):
        raise Reject("independent capture has no gold behind visitor check")
    if record["outcome"] == "no_fact":
        raise Reject("no checkable fact")
    if record["outcome"] == "gone":
        raise Reject("gone")
    if record["outcome"] == "walled" and record.get("cause") not in {
        "login",
        "paywall",
    }:
        raise ValueError("manual wall needs a fixed public cause")
    return {
        "url": url,
        "title": record.get("title", ""),
        "heading": record.get("heading", ""),
        "text": record["text"],
        "links": record.get("links", []),
        "code": record.get("code", []),
        "status": 200,
        "plain": "",
        "manual_outcome": record["outcome"],
        "cause": record.get("cause", ""),
    }
