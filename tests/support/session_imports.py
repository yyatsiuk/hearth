"""Drive a loaded stdio client's import paths in an otherwise fresh interpreter."""

import asyncio
import errno
import json
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

from hearth.config.daemon_paths import uses_loopback
from hearth.mcp import server as mcp

_PAGE = "https://example.org/sample"
_MISSING = "https://example.org/missing"
_SDMX = {
    "structure": {"dimensions": {"observation": [{"id": "day", "values": [{"id": "Monday"}]}]}},
    "dataSets": [{"observations": {"0": [42]}}],
}


class ImportSites:
    """Observe imports without resolving them. Include the source even on worker threads."""

    def __init__(self) -> None:
        self.sites: dict[str, str] = {}

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        frame = sys._getframe(1)
        while frame and frame.f_code.co_filename.startswith("<frozen importlib"):
            frame = frame.f_back
        if frame:
            self.sites[fullname] = f"{frame.f_code.co_filename}:{frame.f_lineno}"
        return None


def _stream(arguments: dict[str, Any], revision: str) -> bytes:
    urls = arguments["urls"]
    query = arguments.get("query")
    start = {"urls": urls, "query": query, "catalog": revision, "max_chars_each": 400}
    if len(urls) == 1:
        frames = [start, {"text": "finished batch", "catalog": revision}]
    else:
        doc = {
            "url": urls[0],
            "final_url": urls[0],
            "fetched_at": "2025-01-01T00:00:00Z",
            "status": "ok",
            "content_type": "json",
            "markdown": json.dumps(_SDMX),
        }
        if urls[0].endswith("/table"):
            doc.update(
                content_type="office",
                markdown="Rows: first 10\n" + "| 12 |\n" * 100,
                meta={"table_lookup": "true"},
            )
        elif urls[0].endswith("/shop"):
            doc.update(content_type="html", tier="fallback", markdown="**Price** $12 · pickup")
        frames = [start, [0, doc]]  # EOF with one received row and one missing row.
    return "".join(json.dumps(frame) + "\n" for frame in frames).encode()


@contextmanager
def _unreachable_daemon() -> Iterator[Callable[[], object]]:
    """A daemon's address without a daemon, and a check that a client tried to connect.

    The connection fails below HTTPX, so the real HTTP/1 and AnyIO transport setup counts
    in the dependency measurement.
    """
    if uses_loopback():
        # A client asks for the home's lock before it connects, and Windows connects without
        # `socket.connect`. Hang up on a real connection instead of refusing one there.
        from tests.support.home_owner import loopback_address  # noqa: PLC0415

        tried = threading.Event()

        def hang_up() -> None:
            listener.accept()[0].close()
            tried.set()

        def assert_tried() -> None:
            assert tried.wait(5), "the client did not connect"

        with (
            loopback_address() as listener,
            patch("hearth.daemon.client.CATALOG_WAIT_S", 10),
        ):
            threading.Thread(target=hang_up, daemon=True).start()
            yield assert_tried
        return
    path = mcp.paths().socket
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(exist_ok=False)
    refused = ConnectionRefusedError(errno.ECONNREFUSED, "fixture socket")
    with patch.object(socket.socket, "connect", side_effect=refused) as connect:
        yield connect.assert_called


async def _drive() -> None:
    server = mcp.server
    assert not mcp.paths().socket.exists()
    packaged = await server.list_tools()
    names = {tool.name for tool in packaged}
    assert {"batch_scrape", "library_list"} <= names
    with _unreachable_daemon() as assert_tried:
        assert await server.list_tools() == packaged
        assert_tried()
        await _drive_calls(packaged, names)


async def _drive_calls(packaged: list[Any], names: set[str]) -> None:
    server = mcp.server

    # HTTPX has now been imported by catalog_once. Replace only its I/O for the rest.
    import httpx  # noqa: PLC0415

    revision = "fixture"
    catalog_reads = 0

    async def respond(
        transport: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        nonlocal catalog_reads
        endpoint = request.url.path
        if endpoint == "/v1/health":
            settings = mcp.Settings()
            health = {
                "version": mcp.__version__,
                "pid": 42,
                "build_id": sys.modules["hearth.daemon.build"].LOADED_BUILD,
                "policy_hash": settings.policy_hash,
                "policy_identity": [i.model_dump(mode="json") for i in settings.policy_identity],
            }
            return httpx.Response(200, json=health)
        if endpoint == "/v1/reply/catalog/all":
            catalog_reads += 1
            tools = [t.model_dump(by_alias=True) for t in packaged]
            return httpx.Response(200, json={"revision": revision, "tools": tools})
        assert request.method == "POST" and endpoint.startswith("/v1/reply/tools/")
        name = endpoint.rsplit("/", 1)[1]
        call = json.loads(await request.aread())
        assert name in names and call["source"] == "mcp"
        if name == "batch_scrape":
            media = "application/x-hearth-batch-reply+ndjson"
            assert request.headers["Accept"] == media
            return httpx.Response(
                200, headers={"Content-Type": media}, content=_stream(call["arguments"], revision)
            )
        return httpx.Response(200, json={"text": f"called {name}", "catalog": revision})

    with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", respond):
        assert await server.list_tools() == packaged
        assert catalog_reads == 1
        revision = "changed"
        for name in sorted(names):
            arguments = {"urls": [_PAGE]} if name == "batch_scrape" else {}
            reply = await server.call_tool(name, arguments)
            expected = "finished batch" if name == "batch_scrape" else f"called {name}"
            assert reply.content[0].text == expected, reply
        assert catalog_reads == 2  # The first call announced the changed catalog.
        for url, query, expected in (
            (_PAGE, None, "SDMX observations, one row each"),
            (_PAGE, "Monday", "SDMX observations, the rows the query names"),
            (_PAGE + "/table", None, "Excerpt shortened to fit."),
            (_PAGE + "/shop", None, "Prices, stock, pickup and delivery below"),
        ):
            reply = await server.call_tool(
                "batch_scrape", {"urls": [url, _MISSING], "query": query}
            )
            text = reply.content[0].text
            assert expected in text and "ended after 1 of 2 pages" in text, text

    validation = mcp.ValidationError.from_exception_data(
        "sample", [{"type": "missing", "loc": ("name",), "input": {}}]
    )
    for exc, message in (
        (mcp.DaemonUnavailable(), "Local daemon is unavailable"),
        (mcp.ServiceError("bad reply"), "bad reply"),
        (validation, "Field required"),
        (ValueError("invalid value"), "invalid value"),
        (OSError("read failure"), "read failure"),
    ):
        with patch("hearth.daemon.client.ServiceClient.reply", side_effect=exc):
            result = await server.call_tool("library_list", {})
        assert result.content[0].text.startswith("Hearth could not complete this request")
        assert message in result.content[0].text


def run(load: Callable[[], object]) -> None:
    load()
    before = set(sys.modules)
    sites = ImportSites()
    package = Path(mcp.__file__).resolve().parents[1]
    files = set()

    def record_open(event: str, args: tuple[Any, ...]) -> None:
        if event == "open" and isinstance(args[0], str):
            path = Path(args[0]).resolve()
            if path.is_relative_to(package) and path.suffix not in {".py", ".pyc"}:
                files.add(str(path.relative_to(package)))

    sys.addaudithook(record_open)
    sys.meta_path.insert(0, sites)
    try:
        with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected child")):
            asyncio.run(_drive())
    finally:
        sys.meta_path.remove(sites)
    late = sorted(sys.modules.keys() - before)
    third_party = [
        name
        for name in late
        if "site-packages" in (getattr(sys.modules[name], "__file__", "") or "")
        and not name.startswith("hearth.")
    ]
    print("Late third-party modules:", ", ".join(third_party) or "none")
    missed = [
        f"{name} from {sites.sites.get(name, 'unknown')}"
        for name in late
        if name.startswith("hearth.")
    ]
    assert not missed, "Hearth modules first imported after session load:\n" + "\n".join(missed)
    assert not files, f"Packaged files first read after session load: {sorted(files)}"


if __name__ == "__main__":
    run(lambda: mcp.session_build.start().result())
