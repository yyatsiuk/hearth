"""A proxied Chrome download keeps its connected-peer guard and PDF content."""

from urllib.parse import urlsplit

import pytest
from tests.support.auth_proxy import AuthProxy
from tests.support.egress_engine import REFERENCE, restrict_to_loopback, synthetic_credentials

from hearth.config import Settings
from hearth.engine import Engine

pytestmark = pytest.mark.browser


async def test_proxied_chrome_download_keeps_peer_guard_and_pdf_content(
    fixture_server: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.egress.selection.load_proxy_credentials", synthetic_credentials)
    port = urlsplit(fixture_server).port
    assert port is not None
    async with AuthProxy("socks5", (port,)) as proxy:
        settings = Settings(
            egress={"nord": {"proxy": proxy.url, "credentials": REFERENCE}},
            routing={"scrape": "nord"},
        )
        async with Engine(settings) as engine:
            restrict_to_loopback(engine.gate)
            document = await engine.scrape(fixture_server + "/download")
        assert document.ok, (document.error, proxy.targets)
        assert document.tier == "browser" and document.content_type == "pdf"
        assert "Fixture paper with real selectable text" in document.markdown
        assert document.diagnostics.egress == "nord"
        assert proxy.targets and all(target_port == port for _, target_port in proxy.targets)
