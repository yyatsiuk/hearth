"""Loopback SearXNG recorder for paired evals. One file per request; reuse it on later runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx


class Recorder:
    def __init__(self, directory: Path, upstream_port: int) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.upstream = f"http://127.0.0.1:{upstream_port}"
        self.locks: dict[str, threading.Lock] = {}
        self.guard = threading.Lock()
        self.last: dict[str, float] = {}

    def answer(self, path: str) -> dict[str, Any]:
        parts = urlsplit(path)
        engine = parse_qs(parts.query).get("engines", ["config"])[0]
        with self.guard:
            if query := parse_qs(parts.query).get("q"):
                with (self.directory / "calls.jsonl").open("a") as log:
                    log.write(json.dumps(query[0]) + "\n")
            lock = self.locks.setdefault(engine, threading.Lock())
        # A timed-out caller can leave a request running. Serialize by engine through the
        # receipt of the reply, so another request cannot slip past the first 429.
        with lock:
            file = self.directory / (hashlib.sha256(path.encode()).hexdigest() + ".json")
            if file.exists():
                record = json.loads(file.read_text())
                time.sleep(record["seconds"])
                cached: dict[str, Any] = record["data"]
                return cached
            stop = self.directory / ("stopped-" + hashlib.sha256(engine.encode()).hexdigest())
            elapsed = 0.0
            if stop.exists():
                data = {
                    "results": [],
                    "unresponsive_engines": [[engine, "rate limited earlier in run"]],
                }
            else:
                time.sleep(max(0, self.last.get(engine, 0) + 2 - time.monotonic()))
                started = self.last[engine] = time.monotonic()
                try:
                    response = httpx.get(
                        self.upstream + path,
                        timeout=16,
                        trust_env=False,
                        headers={"X-Forwarded-For": "127.0.0.1"},
                    )
                    response.raise_for_status()
                    data = response.json()
                except (httpx.HTTPError, ValueError) as exc:
                    data = {"results": [], "unresponsive_engines": [[engine, str(exc)]]}
                elapsed = time.monotonic() - started
                if any(
                    any(
                        marker in str(reason).lower()
                        for marker in ("429", "too many requests", "rate limit")
                    )
                    for _, reason in data.get("unresponsive_engines", [])
                ):
                    stop.write_text(engine)
            record = {"path": path, "seconds": elapsed, "data": data}
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps(record))
            tmp.replace(file)
            return data


def serve(recorder: Recorder, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if urlsplit(self.path).path not in {"/config", "/search"}:
                self.send_error(404)
                return
            reply = recorder.answer(self.path)
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                # Hearth stopped waiting for this engine; its full list is still on disk.
                pass

        def log_message(self, format: str, *args: object) -> None:
            # Each input and response is already recorded in the caller's output directory.
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--upstream-port", required=True, type=int)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    serve(Recorder(args.out, args.upstream_port), args.port)
