import threading

import pytest

from hearth.engine import Engine
from hearth.engine.browser import page_read
from hearth.engine.snapshot import page as snapshot
from hearth.models import ScrapeOptions

pytestmark = pytest.mark.browser


async def test_capture_and_extraction_leave_event_loop_free(fixture_server, monkeypatch):
    decoding_threads = []
    extraction_threads = []
    validation_threads = []
    decode = snapshot.decode_snapshot
    extract = page_read.from_snapshot
    validate = snapshot.PageSnapshot.__post_init__

    def observed_validate(value):
        validation_threads.append(threading.get_ident())
        return validate(value)

    def observed_decode(*args, **kwargs):
        decoding_threads.append(threading.get_ident())
        return decode(*args, **kwargs)

    def observed_extract(*args, **kwargs):
        extraction_threads.append(threading.get_ident())
        return extract(*args, **kwargs)

    monkeypatch.setattr(snapshot, "decode_snapshot", observed_decode)
    monkeypatch.setattr(page_read, "from_snapshot", observed_extract)
    monkeypatch.setattr(snapshot.PageSnapshot, "__post_init__", observed_validate)
    async with Engine() as engine:
        result = await engine.scrape(fixture_server + "/article", ScrapeOptions(timeout_s=15))
    assert result.status == "ok", result.error
    assert len(decoding_threads) == 1
    assert len(extraction_threads) == 1
    assert threading.get_ident() not in decoding_threads + extraction_threads + validation_threads
