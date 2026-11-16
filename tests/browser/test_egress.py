"""Real Chrome must use the selected fixed routes for navigations and subresources."""

from pathlib import Path
from typing import Literal

import pytest
from tests.support.auth_proxy import AuthProxy, tls_fixture
from tests.support.egress_engine import REFERENCE, synthetic_credentials
from tests.support.egress_site import CHILD_MARKER, MAIN_MARKER, egress_site

from hearth.config import Settings
from hearth.engine import Engine

pytestmark = pytest.mark.browser


@pytest.fixture(autouse=True)
def proxy_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hearth.egress.selection.load_proxy_credentials", synthetic_credentials)


@pytest.mark.parametrize("kind", ["http", "https", "socks5"])
async def test_chrome_navigation_and_subresource_use_fixed_proxy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: Literal["http", "https", "socks5"],
) -> None:
    context = None
    if kind == "https":
        context, certificate = tls_fixture(tmp_path)
        monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
    with egress_site() as site:
        async with AuthProxy(kind, (site.port,), ssl_context=context) as proxy:
            settings = Settings(
                egress={"nord": {"proxy": proxy.url, "credentials": REFERENCE}},
                routing={"scrape": "nord"},
            )
            async with Engine(settings) as engine:
                document = await engine.scrape(site.base + "/article")
            assert document.ok, document.error
            content = document.markdown.replace("\\_", "_")
            assert MAIN_MARKER in content and CHILD_MARKER in content
            assert len(proxy.targets) >= 2 and proxy.auth_attempts >= 2
            assert document.diagnostics.egress == "nord"
            assert all(not hit.proxy_authorization_present for hit in site.hits)


async def test_chrome_auth_failure_is_an_egress_error_without_direct_requests() -> None:
    with egress_site() as site:
        async with AuthProxy("http", (site.port,)) as proxy:
            proxy.reject_auth = True
            settings = Settings(
                egress={"nord": {"proxy": proxy.url, "credentials": REFERENCE}},
                routing={"scrape": "nord"},
            )
            async with Engine(settings) as engine:
                document = await engine.scrape(site.base + "/article")
            assert document.status == "error" and document.block
            assert document.block.kind == "egress_unavailable"
            assert document.diagnostics.egress == "nord"
            assert not site.hits and not proxy.targets


async def test_subresource_machine_pin_failure_fails_the_whole_document(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = tmp_path / "pins.toml"
    policy.write_text('[[policy]]\nhost="localhost"\negress="office"\n')
    monkeypatch.setenv("HEARTH_POLICY_FILE", str(policy))
    with egress_site() as site:
        async with (
            AuthProxy("http", (site.port,)) as primary,
            AuthProxy("http", (site.port,)) as child,
        ):
            child.reject_auth = True
            settings = Settings(
                egress={
                    name: {"proxy": proxy.url, "credentials": REFERENCE}
                    for name, proxy in (("nord", primary), ("office", child))
                },
                routing={"scrape": "nord"},
            )
            async with Engine(settings) as engine:
                document = await engine.scrape(site.base + "/article")
            assert document.status == "error" and document.block
            assert document.block.kind == "egress_unavailable" and "office" in document.error
            assert primary.targets and child.auth_attempts and not child.targets
            assert not any(hit.path == "/child.js" for hit in site.hits)
