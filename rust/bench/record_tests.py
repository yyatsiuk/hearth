"""A pytest plugin: records the same functions while hearth's own unit tests run. Their pages are
synthetic and reach the rules that few real pages do.

usage: HEARTH_RUST_TESTS=1 pytest -p record_tests tests/unit/engine -q     (through the queue)
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator

import pages
import pytest
import record
import zstandard

FEW = 12
recorder = record.Recorder()
modules: dict[str, record.Page] = {}
marks: dict[str, set[bytes]] = {}


def pytest_configure() -> None:
    record.EACH = FEW
    recorder.install()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    name = item.path.stem
    recorder.page = modules.setdefault(name, record.Page())
    recorder.ready, recorder.seen = marks.setdefault(name, set()), Counter()
    recorder.calls.clear()
    yield
    recorder.page = None


def pytest_sessionfinish() -> None:
    folder = pages.HOME / "tests"
    folder.mkdir(parents=True, exist_ok=True)
    for name, page in modules.items():
        if page.cases:
            (folder / f"{name}.case.zst").write_bytes(
                zstandard.ZstdCompressor(level=3).compress(page.bytes())
            )
    print(
        f"\nrecorded {sum(recorder.kept.values())} cases of {len(recorder.kept)} functions "
        f"in {len(modules)} test files"
    )
