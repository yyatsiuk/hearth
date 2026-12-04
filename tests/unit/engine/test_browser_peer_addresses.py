from pathlib import Path
from typing import cast

import pytest
from playwright.async_api import Page

from hearth.config import PolicySettings, Settings
from hearth.daemon.documents import AdmittedEngine
from hearth.engine import Engine
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.ladder import outcomes
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("[2606:50c0:8002::154]", True),
        ("[::1]", False),
        ("[::ffff:8.8.8.8]", True),
        ("[::ffff:127.0.0.1]", False),
        ("[2606:50c0:8002::154%en0]", True),
        ("2606:50c0:8002::154%en0", True),
        ("[fe80::1%en0]", False),
        ("127.0.0.1", False),
        ("invalid", False),
    ],
)
@pytest.mark.parametrize("allow_private", [False, True])
def test_real_policy_accepts_chrome_address_forms(
    address: str, public: bool, allow_private: bool
) -> None:
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=allow_private)))
    allowed = (allow_private or public) and address != "invalid"
    assert gate.address_allowed(address) is allowed
    reader = BrowserFetch(cast(Page, None), gate, "https://example.com")
    reader._check_address({"remoteIPAddress": address})
    assert (reader.failure is None) is allowed


def test_browser_normalizes_peer_before_calling_real_gate() -> None:
    class RecordingPolicy(PolicyGate):
        def address_allowed(self, ip: str) -> bool:
            seen.append(ip)
            return super().address_allowed(ip)

    seen: list[str] = []
    reader = BrowserFetch(cast(Page, None), RecordingPolicy(Settings()), "https://example.com")
    version = reader._check_address({"remoteIPAddress": "[2606:50c0:8002::154%en0]"})
    assert seen == ["2606:50c0:8002::154"]
    assert reader.failure is None
    assert version == 6


def test_peer_family_belongs_to_document_not_later_subresources() -> None:
    reader = BrowserFetch(cast(Page, None), PolicyGate(Settings()), "https://example.com")
    reader._response_received(
        {"frameId": "", "type": "Document", "response": {"remoteIPAddress": "8.8.8.8"}}
    )
    assert reader.connected_ip_version == 4
    reader._response_received(
        {
            "frameId": "",
            "type": "Script",
            "response": {"remoteIPAddress": "[2606:50c0:8002::154]"},
        }
    )
    assert reader.connected_ip_version == 4
    reader._response_received({"frameId": "", "type": "Image", "response": {}})
    assert reader.connected_ip_version == 4
    reader._response_received(
        {"frameId": "", "type": "Script", "response": {"remoteIPAddress": "[::1]"}}
    )
    assert isinstance(reader.failure, PermissionError)


@pytest.mark.parametrize(
    "reason",
    [
        "private_address: connected address 127.0.0.1 is denied",
        "Private or non-public network address refused",
    ],
)
async def test_connected_address_refusal_has_the_private_url_guidance(
    reason: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    async with Engine() as engine:
        denied_url = await AdmittedEngine(engine, engine.gate).scrape("http://127.0.0.1/")
    connected = outcomes.error("https://example.com/", reason)
    assert connected.block and denied_url.block
    assert connected.block.kind == "private_address"
    assert connected.block.suggestion == denied_url.block.suggestion
    assert "policy_defaults.allow_private_hosts" in render_document(connected)
    assert not connected.markdown
