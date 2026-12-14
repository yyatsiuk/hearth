"""Hand Crawl4AI the harness proxy the hostname, without a local lookup first.

The image's pinning proxy resolves the target name and only then CONNECTs to
HTTP_PROXY. The shell network has no outside resolver, so that lookup fails
before the proxy is used. Replacing the pin with the original hostname makes
the harness proxy resolve and pin the public address. Same exit IP. This is
not a stealth, fingerprint, or captcha option.

NO_PROXY lists the sidecar's own names so its MCP bridge reaches its REST API
directly. A crawl target on that list would skip the harness proxy too, so it is
refused here, as the harness proxy refused it before.
"""

import importlib
import ipaddress
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit


def _same_address(host: str, entry: str) -> bool:
    try:
        return ipaddress.ip_address(host) in ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return False


def bypassed(host: str) -> bool:
    """True when NO_PROXY would send this host past the harness proxy."""
    low = host.lower().strip("[]").rstrip(".")
    raw = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    for entry in (item.strip().lower().lstrip(".") for item in raw.split(",")):
        if not entry:
            continue
        if entry in ("*", low) or low.endswith("." + entry) or _same_address(low, entry):
            return True
    return False


def install(module: Any) -> None:
    """Replace module.resolve_and_pin so it does not call the system resolver."""

    def resolve_and_pin(url: str) -> Any:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in {"http", "https"} or not host:
            raise ValueError("unsupported crawl URL")
        if bypassed(host):
            raise module.EgressBlocked()
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return module.PinnedTarget(parts.scheme, host, port, host)

    module.resolve_and_pin = resolve_and_pin


def _install_if_present(folder: str | None = None) -> None:
    # sitecustomize runs before the server's folder (/app, the working directory) is on
    # sys.path, so a plain import found nothing and the pin was never replaced: every
    # crawl URL failed its own lookup as "URL blocked (SSRF protection)". Import the
    # module from the working directory once; sys.path is left as it was.
    where = folder or str(Path.cwd())
    if not (Path(where) / "egress_broker.py").is_file():
        return
    sys.path.insert(0, where)
    try:
        module = importlib.import_module("egress_broker")
    finally:
        sys.path.remove(where)
    if isinstance(module, ModuleType):
        install(module)


_install_if_present()
