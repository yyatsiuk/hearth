import pytest

from hearth.config import PolicySettings, Settings
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("8.8.8.8", True),
        ("2606:4700:4700::1111", True),
        ("127.0.0.1", False),
        ("10.0.0.1", False),
        ("100.64.0.1", False),
        ("169.254.169.254", False),
        ("::ffff:127.0.0.1", False),
        ("fc00::1", False),
        ("::", False),
        ("224.0.0.1", False),
        ("not-an-ip", False),
    ],
)
def test_gatekeeper_exposes_remote_address_check(address: str, public: bool) -> None:
    assert callable(getattr(Gatekeeper, "address_allowed", None))
    gate = PolicyGate(Settings())
    assert gate.address_allowed(address) is public


def test_remote_address_override_still_requires_an_ip() -> None:
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    assert gate.address_allowed("127.0.0.1")
    assert not gate.address_allowed("invalid")
