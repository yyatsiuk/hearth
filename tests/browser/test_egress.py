"""Real Chrome must use the selected fixed routes for navigations and subresources."""

from contextlib import nullcontext
from pathlib import Path
from typing import Literal

import pytest
from playwright.async_api import Browser, Error
from tests.support.auth_proxy import AuthProxy, tls_fixture
from tests.support.egress_engine import REFERENCE, synthetic_credentials
from tests.support.egress_site import CHILD_MARKER, MAIN_MARKER, egress_site
from tests.support.probe_site import serve

from conftest import FixtureHandler
from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.request_context import original_public

pytestmark = pytest.mark.browser


async def test_public_page_keeps_loopback_subresources_on_the_relay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    article = "http://article.invalid/example"

    # Playwright also supplies a default loopback rule. Verify what Hearth hands to
    # Chrome before loading the document, so the driver's default cannot mask a regression.
    new_context = Browser.new_context

    async def checked_context(browser, **options):
        assert "<-loopback>" in options["proxy"]["bypass"].split(","), "missing loopback proxy rule"
        return await new_context(browser, **options)

    monkeypatch.setattr(Browser, "new_context", checked_context)

    async def resolve(host: str) -> tuple[str, ...]:
        # The document is fulfilled in Chrome. No public address is contacted.
        assert host in {"article.invalid", "image.localhost"}
        return ("1.1.1.1",) if host == "article.invalid" else ("127.0.0.1",)

    settings = Settings(policy_defaults={"allow_private_hosts": False})
    gate = PolicyGate(settings, resolver=resolve)
    assert (await gate.allows(article)).allowed
    with serve() as target:
        image = target.url("/image", host="image.localhost")
        frame = target.url("/frame", host="127.0.0.1")
        async with (
            Engine(settings, gate=gate) as engine,
            engine.browser_reader.page() as (page, bridge),
        ):
            await page.route(
                article,
                lambda route: route.fulfill(
                    content_type="text/html",
                    body=(
                        f'<main>Fixture article</main><img src="{image}">'
                        f'<iframe src="{frame}"></iframe>'
                    ),
                ),
            )
            await page.goto(article, wait_until="load")
            assert await page.locator("main").inner_text() == "Fixture article"
            for url in (image, frame):
                assert isinstance(bridge.refusal(url), PermissionError), url
                assert not bridge.was_forwarded(url)
        assert target.accepts == 0 and not target.requests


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
    policy.write_text('[[policy]]\nhost="localhost"\negress="office"\n', encoding="utf-8")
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


@pytest.mark.parametrize("original", [False, True], ids=["ordinary", "original-public"])
async def test_direct_browser_uses_the_gate_resolver(fixture_server: str, original: bool) -> None:
    # Only the gate knows this fixture name. A successful navigation proves Chrome used
    # its admitted address. Refusing that address must leave the server untouched.
    url = fixture_server.replace("127.0.0.1", "reader.invalid") + "/article"
    options = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False)

    async def resolve(host: str) -> tuple[str, ...]:
        assert host == "reader.invalid"
        return ("::1", "127.0.0.1")

    for allow in (False, True):
        settings = Settings(
            policy_defaults={"allow_private_hosts": allow},
            http_first={"enabled": False},
            recovery={"archive": False, "open_copy": False},
        )
        gate = PolicyGate(settings, resolver=resolve)
        before = FixtureHandler.hits.count("/article")
        async with Engine(settings, gate=gate) as engine:
            with original_public(lambda _: True) if original else nullcontext():
                if not allow:
                    # Exercise the transport even when the engine could refuse early. The
                    # installed relay must refuse this navigation before contacting the origin.
                    async with engine.browser_reader.page() as context:
                        page, bridge = context[0], context[1]
                        assert bridge is not None, "public browser has no address-pinning relay"
                        try:
                            response = await page.goto(url)
                        except Error as error:
                            assert "net::ERR_" in str(error)
                        else:
                            assert response is not None and response.status == 502
                        assert isinstance(bridge.refusal(url), PermissionError)
                        assert not bridge.was_forwarded(url)
                doc = await engine.scrape(url, options)
        if allow:
            assert doc.ok and "| alpha | 42 |" in doc.markdown, doc.error
            assert FixtureHandler.hits.count("/article") == before + 1
        else:
            assert doc.block and doc.block.kind == "private_address"
            assert FixtureHandler.hits.count("/article") == before
