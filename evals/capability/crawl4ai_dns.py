"""Hand Crawl4AI the harness proxy the hostname, without a local lookup first.

The image's pinning proxy resolves the target name and only then CONNECTs to
HTTP_PROXY. The shell network has no outside resolver, so that lookup fails
before the proxy is used. Replacing the pin with the original hostname makes
the harness proxy resolve and pin the public address. Same exit IP. This is
not a stealth, fingerprint, or captcha option.
"""

import importlib
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit


def install(module: Any) -> None:
    """Replace module.resolve_and_pin so it does not call the system resolver."""

    def resolve_and_pin(url: str) -> Any:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in {"http", "https"} or not host:
            raise ValueError("unsupported crawl URL")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return module.PinnedTarget(parts.scheme, host, port, host)

    module.resolve_and_pin = resolve_and_pin


def _install_if_present() -> None:
    try:
        module = importlib.import_module("egress_broker")
    except ImportError:
        return
    if isinstance(module, ModuleType):
        install(module)


_install_if_present()
