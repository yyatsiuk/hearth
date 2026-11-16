"""Production Engine with synthetic credentials and a fixture-only loopback allowlist."""

import ipaddress
import logging
from urllib.parse import urlsplit

from pydantic import SecretStr

from hearth.config import Settings
from hearth.egress import selection
from hearth.egress.credentials import ProxyCredentials
from hearth.engine import Engine
from hearth.ports import Admission, DocumentCache, Gatekeeper
from tests.support.auth_proxy import PASSWORD, USERNAME

REFERENCE = "keychain:hearth-synthetic-proxy"
NONLOCAL_DENIED = "Synthetic fixture denied a non-loopback destination"
logger = logging.getLogger(__name__)


async def synthetic_credentials(reference: str) -> ProxyCredentials | None:
    if reference != REFERENCE:
        return None
    return ProxyCredentials(username=SecretStr(USERNAME), password=SecretStr(PASSWORD))


def restrict_to_loopback(gate: Gatekeeper) -> None:
    original = gate.allows

    async def local_target(url: str) -> Admission:
        if urlsplit(url).hostname not in {"127.0.0.1", "localhost", "::1"}:
            logger.warning(NONLOCAL_DENIED)
            return Admission(allowed=False, reason="Synthetic fixture denies non-loopback targets")
        return await original(url)

    gate.allows = local_target  # type: ignore[method-assign]


class EgressEngine(Engine):
    def __init__(self, settings: Settings, *, cache: DocumentCache, gate: Gatekeeper) -> None:
        for route in settings.egress.values():
            host = urlsplit(route.proxy).hostname
            assert host and ipaddress.ip_address(host).is_loopback
            assert route.credentials == REFERENCE
        selection.load_proxy_credentials = synthetic_credentials
        restrict_to_loopback(gate)
        super().__init__(settings, cache=cache, gate=gate)
