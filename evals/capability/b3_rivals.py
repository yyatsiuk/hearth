"""The Tavily and PageSift reader arms: their MCP config, key handling and run guards.

Both servers run over stdio inside the arm's own container and reach the web through the
harness egress proxy, like wigolo. Tavily's key is read once per run from a file the owner
names in CAPBENCH_TAVILY_KEY_FILE. It is
never an argument, never in the MCP config and never logged. A mode 0600 copy is mounted
read-only for the server and deleted when the run ends.

A tool reply that the harness or the provider account caused voids the run instead of
scoring it (the Crawl4AI lesson of 2026-12-14, when every call failed and was scored).
"""

import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from evals.capability.containers import PROXY
from evals.capability.invalid import InvalidRun

TAVILY_VERSION = "0.2.22"
PAGESIFT_VERSION = "1.8.1"
TAVILY_TAG = f"capbench-claude-tavily:{TAVILY_VERSION}"
PAGESIFT_TAG = f"capbench-claude-pagesift:{PAGESIFT_VERSION}"
KEY_ENV = "CAPBENCH_TAVILY_KEY_FILE"
TAVILY_CONFIG = "/run/secrets/tavily-mcp.json"
TAVILY_KEY = "/run/secrets/tavily.key"
# The server reads the key from the mounted file at start and refuses to start without one:
# tavily-mcp with an empty key runs in keyless mode on Tavily's anonymous quota, and its calls
# still succeed, so a key lost on the way would go unnoticed. Reading the file in the start
# command makes a missing key fail the server's start instead.
_TAVILY_START = (
    f'test -s {TAVILY_KEY}; TAVILY_API_KEY="$(cat {TAVILY_KEY})"; '
    'test -n "$TAVILY_API_KEY"; export TAVILY_API_KEY; exec tavily-mcp'
)
# Search and extract only. Crawl, map and research spend credits by the page.
TAVILY_TOOLS = ("mcp__tavily__tavily_search", "mcp__tavily__tavily_extract")
TAVILY_DENIED = tuple(f"mcp__tavily__tavily_{name}" for name in ("crawl", "map", "research"))
RIVALS = {"cc_tavily": "mcp__tavily__", "cc_pagesift": "mcp__pagesift__"}
# The two image IDs live beside pin.json, never in it: grade.py keys saved grader votes and
# identities by pin.json's digest, and adding keys there would re-grade every run.
RIVAL_PIN = "pin-rivals.json"
RIVAL_IMAGES = {"tavily_image": TAVILY_TAG, "pagesift_image": PAGESIFT_TAG}
_PROXY_ENV = dict.fromkeys(("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"), PROXY)


def rival_images(runtime: Path) -> dict[str, str]:
    """The pinned rival image IDs from runtime/pin-rivals.json, or none if it is absent."""
    path = runtime / RIVAL_PIN
    if not path.is_file():
        return {}
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, dict) or set(raw) - set(RIVAL_IMAGES):
        raise ValueError(f"{RIVAL_PIN} holds only {', '.join(sorted(RIVAL_IMAGES))}")
    images = {key: str(value) for key, value in raw.items()}
    if any(not re.fullmatch(r"sha256:[0-9a-f]{64}", value) for value in images.values()):
        raise ValueError(f"{RIVAL_PIN} pins images by their immutable image ID")
    return images


def write_rival_images(runtime: Path, images: dict[str, str]) -> Path:
    """Write runtime/pin-rivals.json, mode 0600, in pin.json's style. pin.json is not read."""
    path = runtime / RIVAL_PIN
    prior = rival_images(runtime)
    for key, image in images.items():
        if prior.get(key) and prior[key] != image:
            raise ValueError(f"pin changed: {key}")
    _private(path, json.dumps({**prior, **images}, indent=2) + "\n")
    return path


def pagesift_server() -> dict[str, object]:
    """The README quick start, `pagesift mcp`, with no config file: stealth stays off."""
    return {"command": "pagesift", "args": ["mcp"], "env": dict(_PROXY_ENV)}


def tavily_config() -> dict[str, object]:
    """The server's defaults, started with the key read from its mounted file."""
    server = {"command": "sh", "args": ["-ec", _TAVILY_START], "env": dict(_PROXY_ENV)}
    return {"mcpServers": {"tavily": server}}


def unconfigured(arm: str, image: str) -> str | None:
    """Why this machine cannot run the arm yet. Such an arm is skipped, never journaled,
    so a missing image pin or key file cannot exhaust retries into a scored failure."""
    if arm not in RIVALS:
        return None
    if not image:
        return f"{arm}: pin its image in {RIVAL_PIN} (b3_setup --rival-images)"
    if arm == "cc_tavily" and not os.environ.get(KEY_ENV):
        return f"{arm}: set {KEY_ENV}"
    return None


def key_file() -> Path:
    raw = os.environ.get(KEY_ENV, "")
    if not raw:
        raise InvalidRun("arm setup", f"{KEY_ENV} is not set", cause="harness")
    path = Path(raw).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise InvalidRun("arm setup", "Tavily key file is missing", cause="harness")
    return path


def _key(path: Path) -> str:
    value = path.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,200}", value):
        # Never echo the value. Keyless mode would run on Tavily's anonymous quota.
        raise InvalidRun("arm setup", "Tavily key file does not hold one key", cause="harness")
    return value


def _private(path: Path, text: str) -> None:
    path.touch(mode=0o600)
    path.chmod(0o600)
    path.write_text(text, encoding="utf-8")


@contextmanager
def tavily_files(work: Path) -> Iterator[tuple[Path, Path]]:
    """Write the 0600 key file and MCP config for one run, and delete the key afterwards."""
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = work / "tavily.key"
    config = work / "tavily-mcp.json"
    _private(env, _key(key_file()) + "\n")
    _private(config, json.dumps(tavily_config()) + "\n")
    try:
        yield env.resolve(), config.resolve()
    finally:
        env.unlink(missing_ok=True)


# --- run guards -------------------------------------------------------------------------

# tavily-mcp 0.2.22 writes "Tavily API error: <detail>" for any failed API request. The
# detail is the JSON body when Tavily answered, else axios's own message.
_TAVILY_ERROR = "Tavily API error:"
_DNS = re.compile(r"getaddrinfo|ENOTFOUND|EAI_AGAIN|name resolution|DNS", re.I)
_AUTH = re.compile(r"unauthori[sz]ed|invalid api key|missing api key|forbidden", re.I)
_CREDITS = re.compile(
    r"usage limit|exceeds your plan|pay-as-you-go|credits?\b|payment required", re.I
)
_RATE = re.compile(r"rate limit|too many requests", re.I)
_STATUS = re.compile(r"status code (\d{3})")
# A bare status from axios. 432 and 433 are Tavily's plan and pay-as-you-go limits. A 400 is
# the agent's own arguments. Anything else, a status from the proxy or none, is transport.
_BARE_STATUS: dict[str, str | None] = {
    "400": None,
    "401": "auth",
    "402": "credits",
    "432": "credits",
    "433": "credits",
    "429": "rate_limit",
}

# PageSift's MCP replies "CODE: message" with structuredContent {"code": CODE}.
_PAGESIFT_DNS = "DNS_FAILURE"
_PROXY_DOWN = re.compile(r"tunnel error: (?!unsuccessful)|proxy", re.I)
_TUNNEL_REFUSED = "tunnel error: unsuccessful"

# Error types voided as the provider account's state, which waits instead of retrying.
VENDOR_TYPES = frozenset({"auth", "credits", "rate_limit"})


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(item.get("text") or "") for item in content if isinstance(item, dict))
    return ""


def tavily_error(text: str) -> str | None:
    """The type of a harness- or account-caused Tavily reply, or None."""
    if not text.startswith(_TAVILY_ERROR):
        return None
    detail = text.removeprefix(_TAVILY_ERROR).strip().split("\nDocumentation:", 1)[0]
    if detail.startswith(("{", '"')):
        # Tavily answered with a body. Only its account states void the run; a 400 for
        # the agent's own arguments is the agent's result.
        for kind, pattern in (("credits", _CREDITS), ("rate_limit", _RATE), ("auth", _AUTH)):
            if pattern.search(detail):
                return kind
        return None
    # No body from Tavily: axios's own message, so the request failed before Tavily or
    # Tavily answered with a bare status.
    if _DNS.search(detail):
        return "dns"
    status = _STATUS.search(detail)
    code = status.group(1) if status else ""
    return _BARE_STATUS.get(code, "proxy")


def pagesift_error(text: str) -> str | None:
    """The type of a PageSift reply that the harness caused, or the refused-tunnel kind."""
    if text.startswith(_PAGESIFT_DNS):
        # The arm has no resolver. A local lookup means PageSift skipped the proxy.
        return "dns"
    if text.startswith("NETWORK_ERROR"):
        if _TUNNEL_REFUSED in text:
            return "tunnel_refused"
        if _PROXY_DOWN.search(text):
            return "proxy"
    return None


def _blocks(event: dict[str, Any]) -> list[dict[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [block for block in content or [] if isinstance(block, dict)]


def _calls(events: list[dict[str, Any]], prefix: str) -> Iterator[tuple[dict[str, Any], str]]:
    uses: dict[str, dict[str, Any]] = {}
    for event in events:
        for block in _blocks(event):
            if block.get("type") == "tool_use":
                uses[str(block.get("id") or "")] = block
            elif block.get("type") == "tool_result":
                use = uses.get(str(block.get("tool_use_id") or "")) or {}
                if str(use.get("name") or "").startswith(prefix):
                    yield block, _text(block.get("content"))


def _classify(arm: str, text: str) -> str | None:
    return tavily_error(text) if arm == "cc_tavily" else pagesift_error(text)


# Each server's own error line: Tavily's prefix, or PageSift's "CODE: message".
_FAILED = {
    "cc_tavily": re.compile(re.escape(_TAVILY_ERROR)),
    "cc_pagesift": re.compile(r"([A-Z][A-Z_]+): "),
}


def _other_error(arm: str, text: str) -> str:
    """A failure the agent owns, typed by PageSift's own code such as robots_disallowed."""
    match = _FAILED[arm].match(text)
    if arm == "cc_pagesift" and match:
        return match.group(1).lower()
    return "tool_error"


def rival_summary(events: list[dict[str, Any]], arm: str) -> dict[str, Any]:
    """Counts only, never text: calls, calls that returned content, and errors by type."""
    calls = content = 0
    errors: dict[str, int] = {}
    for block, text in _calls(events, RIVALS[arm]):
        calls += 1
        kind = _classify(arm, text)
        failed = block.get("is_error") is True or kind is not None or bool(_FAILED[arm].match(text))
        if kind is None and failed:
            kind = _other_error(arm, text)
        if kind is not None:
            errors[kind] = errors.get(kind, 0) + 1
        if not failed and text.strip():
            content += 1
    return {"rival_calls": calls, "rival_content": content, "rival_errors": errors}


# Only codes from the error line itself go into a journal reason, never page text.
_MARK = re.compile(r"status code \d{3}|\b(?:E[A-Z]{4,}|ERR_[A-Z_]+)\b|tunnel error: [a-z ]{1,40}")


def _marks(events: list[dict[str, Any]], arm: str, kind: str) -> list[str]:
    found: set[str] = set()
    for _block, text in _calls(events, RIVALS[arm]):
        if _classify(arm, text) == kind:
            found.update(match.strip() for match in _MARK.findall(text[:300]))
    return sorted(found)


def require_rival_reads(events: list[dict[str, Any]], arm: str) -> None:
    """Void a run whose rival tool returned a harness- or account-caused error.

    A refused tunnel is voided only when every call to the tool was refused: the egress
    proxy answers a name that does not resolve the same way, which is the agent's own miss.
    """
    summary = rival_summary(events, arm)
    errors: dict[str, int] = summary["rival_errors"]
    for kind in sorted(VENDOR_TYPES):
        if errors.get(kind):
            raise InvalidRun("vendor", f"tavily {kind}", cause="vendor")
    for kind in ("proxy", "dns"):
        if errors.get(kind):
            marks = ",".join(_marks(events, arm, kind)) or "no code"
            raise InvalidRun(arm, f"{arm} harness error: {kind} [{marks}]", cause="harness")
    refused = errors.get("tunnel_refused", 0)
    if refused and refused == summary["rival_calls"]:
        raise InvalidRun(arm, f"{arm} harness error: every call refused", cause="harness")
