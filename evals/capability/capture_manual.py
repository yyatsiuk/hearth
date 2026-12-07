"""Logged-out manual observations. No response from a previous refresh certifies this one."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.capability.network import PoolError, Reject
from evals.capability.overlap import key
from evals.neutral.sample import write_private


def observe(root: Path, url: str, fresh: bool) -> dict[str, Any]:
    folder = root / "manual"
    ident = key(url).hex()
    response = folder / (ident + (".refresh.json" if fresh else ".json"))
    request = response.with_suffix(".pending.json")
    if not request.exists():
        write_private(
            request,
            json.dumps(
                {
                    "url": url,
                    "requested_at": datetime.now(UTC).isoformat(),
                    "response": response.name,
                }
            ).encode(),
        )
    req = json.loads(request.read_text())
    if not response.is_file():
        raise PoolError(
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
