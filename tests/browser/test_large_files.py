"""A data file Chrome meets at an address that does not name it goes to the table reader."""

from http.server import BaseHTTPRequestHandler

import pytest
from tests.support.loopback_site import serve_loopback

from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import ScrapeOptions
from hearth.reading.focus import previewing

pytestmark = pytest.mark.browser

_ROWS = "".join(f"{n},Port {n % 7},red\n" for n in range(1, 301))
_CSV = ("id,harbour,lamp_colour\n" + _ROWS).encode()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", 'attachment; filename="lamps.csv"')
        self.send_header("Content-Length", str(len(_CSV)))
        self.end_headers()
        try:
            self.wfile.write(_CSV)
        except OSError:
            self.close_connection = True


async def test_chrome_hands_a_long_data_file_to_the_table_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.engine.direct.client.TEXT_CAP", 2048)
    monkeypatch.setattr("hearth.engine.browser.fetch.TEXT_CAP", 2048)
    settings = Settings(
        policy_defaults={
            "allow_private_hosts": True,
            "default_min_interval_s": 0,
            "default_jitter_s": 0,
        },
        http_first={"enabled": False},
    )
    with serve_loopback(_Handler) as port:
        async with Engine(settings) as engine:
            with previewing(True):
                document = await engine.scrape(
                    f"http://127.0.0.1:{port}/items/7/csv", ScrapeOptions(fallback=False)
                )
    assert document.ok and document.meta.get("table_preview") == "true", document.block
    assert "| Port 1 |" in document.markdown
