"""A root-relative link from a short-link reply, passed back to scrape, says what to add."""

from pathlib import Path

import pytest

from hearth.daemon.documents import AdmittedEngine
from hearth.engine import Engine


@pytest.mark.parametrize(
    ("address", "advice"),
    [
        ("/wiki/Page", "Add the host: https://HOST/wiki/Page"),
        ("//host.example/page", "Add the scheme: https://host.example/page"),
        ("ftp://host.example/x", "Use an absolute http:// or https:// URL."),
    ],
)
async def test_an_address_without_a_host_says_to_add_the_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, address: str, advice: str
) -> None:
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    async with Engine() as engine:
        document = await AdmittedEngine(engine, engine.gate).scrape(address)
    assert document.block and document.block.kind == "unsupported_scheme"
    assert document.block.suggestion.startswith(advice)
