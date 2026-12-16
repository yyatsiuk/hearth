"""Machine pins and job defaults compose at each destination host."""

from pathlib import Path

import pytest

from hearth.config import HostPolicy, Settings
from hearth.policy.gate import PolicyGate
from hearth.request_context import request_scope


async def public_dns(host: str) -> tuple[str, ...]:
    return ("93.184.216.34",)


async def test_job_defaults_and_host_overrides_select_the_actual_destination() -> None:
    gate = PolicyGate(
        Settings(
            routing={"batch": "bulk", "crawl": "bulk", "eval": "evaluation"},
            policy=(
                HostPolicy(host="example-forum.com", egress="fixed"),
                HostPolicy(host="direct.example-forum.com", egress="direct"),
            ),
        ),
        resolver=public_dns,
    )
    with request_scope("crawl"):
        assert (await gate.allows("https://cdn.example.org/")).egress == "bulk"
        assert (await gate.allows("https://www.example-forum.com/")).egress == "fixed"
        assert (await gate.allows("https://direct.example-forum.com/")).egress == "direct"
    with request_scope("eval"):
        assert (await gate.allows("https://cdn.example.org/")).egress == "evaluation"
    assert (await gate.allows("https://cdn.example.org/")).egress == "direct"


async def test_machine_pin_wins_over_home_and_tracks_file_reloads(tmp_path: Path) -> None:
    path = tmp_path / "machine-policy.toml"
    path.write_text('[[policy]]\nhost="example-forum.com"\negress="machine"\n', encoding="utf-8")
    gate = PolicyGate(
        Settings(policy=(HostPolicy(host="api.example-forum.com", egress="direct"),)),
        resolver=public_dns,
    )
    assert (await gate.allows("https://api.example-forum.com/")).egress == "machine"
    path.write_text(
        '[[policy]]\nhost="example-forum.com"\negress="replacement"\n', encoding="utf-8"
    )
    assert (await gate.allows("https://api.example-forum.com/")).egress == "replacement"


async def test_conflicting_matching_machine_pins_refuse_the_host(tmp_path: Path) -> None:
    (tmp_path / "machine-policy.toml").write_text(
        '[[policy]]\nhost="example-forum.com"\negress="fixed"\n'
        '[[policy]]\nhost="api.example-forum.com"\negress="direct"\n',
        encoding="utf-8",
    )
    gate = PolicyGate(Settings(), resolver=public_dns)
    admission = await gate.allows("https://api.example-forum.com/")
    assert not admission.allowed
    assert "Conflicting" in (admission.reason or "")


@pytest.mark.parametrize("field", ["batch", "crawl", "eval", "scrape"])
def test_each_job_route_changes_the_policy_fingerprint(field: str) -> None:
    assert Settings(routing={field: "fixed"}).policy_hash != Settings().policy_hash
