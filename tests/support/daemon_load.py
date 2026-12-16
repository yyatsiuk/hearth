"""Local load reproduction of one flooded host beside ordinary reads, against one daemon.

Run: uv run python -m tests.support.daemon_load [--burners 40] --out <file.json>

The defaults are the mix measured on 2026-11-18; --burners 40 took a 12-core Mac to load
average 40-50. The throwaway home is kept and named in the summary (its daemon log is there).

It starts a daemon in a throwaway HEARTH_HOME with an empty machine policy, a fixture site
on 127.0.0.1 and ::1, and these concurrent lanes for --seconds:

- flood: workers read one host (flood.localhost). Most reads are 404s on the direct tier;
  --slow-share of them are browser reads of a page whose server answers after 5-25 s.
- other: single scrapes of article pages on two other hosts, served after 0.5-4 s.
- heavy: single scrapes of a large page (a long DOM), the CPU-bound part of a read.
- batch: every --batch-every seconds, a batch of 4-9 pages on four further hosts.
- health: one probe a second on a fresh connection, as the client's 1 s probe does.

Every page loads 40 images, so subresource admission runs as on a real page. --burners N
runs N busy loops beside it, standing in for other jobs on a loaded machine. To measure
other code, point PYTHONPATH at that checkout's src/ (the daemon inherits it).

Every request is recorded with its latency and outcome, the load average every second.
No request leaves the machine: every URL is a *.localhost name served by this script.
"""

import argparse
import asyncio
import json
import logging
import os
import random
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import AF_INET6
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

log = logging.getLogger("daemon_load")
WORDS = ("reader", "daemon", "socket", "browser", "page", "budget", "host", "queue", "tab")


GIF = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"


def _article(paragraphs: int, seed: int, assets: int = 40) -> bytes:
    rng = random.Random(seed)
    # Real pages load tens of subresources; each one passes host admission in the daemon.
    images = "".join(f"<img src='/asset/{seed}-{i}.gif' alt=''>" for i in range(assets))
    nav = images + "".join(f"<li><a href='/nav/{i}'>Menu item {i}</a></li>" for i in range(60))
    body = "".join(
        f"<div class='row'><div class='cell'><p>{' '.join(rng.choices(WORDS, k=40))}.</p>"
        "</div></div>" + (f"<h2>Section {i}</h2>" if i % 20 == 0 else "")
        for i in range(paragraphs)
    )
    return (
        f"<!doctype html><html><head><title>Load page {seed}</title></head><body>"
        f"<nav><ul>{nav}</ul></nav><main><h1>Load page {seed}</h1>{body}</main>"
        "<footer>Fixture footer</footer></body></html>"
    ).encode()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        seed = abs(hash(parts.path)) % 100_000
        if parts.path.startswith("/missing/"):
            self._send(404, b"Not found\n", "text/plain")
        elif parts.path.startswith("/slow/"):
            time.sleep(float(query.get("d", ["10"])[0]))
            self._send(200, _article(60, seed), "text/html; charset=utf-8")
        elif parts.path.startswith("/asset/"):
            self._send(200, GIF, "image/gif")
        elif parts.path.startswith("/page/"):
            time.sleep(float(query.get("d", ["0"])[0]))
            self._send(200, _article(int(query.get("n", ["80"])[0]), seed), "text/html")
        else:
            self._send(404, b"Not found\n", "text/plain")


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256


class _Server6(_Server):
    address_family = AF_INET6


@contextmanager
def load_site() -> Iterator[int]:
    """Serve on one port on both loopback families; *.localhost resolves to either."""
    for _ in range(20):
        v4 = _Server(("127.0.0.1", 0), _Handler)
        try:
            v6 = _Server6(("::1", v4.server_port), _Handler)
            break
        except OSError:
            v4.server_close()
    else:
        raise RuntimeError("No port free on both loopback families")
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (v4, v6)]
    for thread in threads:
        thread.start()
    try:
        yield v4.server_port
    finally:
        for server in (v4, v6):
            server.shutdown()
            server.server_close()


class Recorder:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.rows: list[dict[str, Any]] = []

    def add(self, lane: str, began: float, **fields: Any) -> None:
        now = time.monotonic()
        self.rows.append(
            {"lane": lane, "t": round(began - self.started, 3), "s": round(now - began, 3)} | fields
        )


def _timeout(doc: dict[str, Any]) -> bool:
    text = f"{doc.get('error') or ''} {(doc.get('block') or {}).get('kind') or ''}".lower()
    return doc.get("status") == "error" and "timeout" in text


async def _post(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> Any:
    response = await client.post(path, json=body, timeout=200)
    response.raise_for_status()
    return response.json()


async def _scrape(client: httpx.AsyncClient, rec: Recorder, lane: str, url: str, kind: str) -> None:
    began = time.monotonic()
    body = {"cwd": Path.cwd().anchor, "url": url, "options": {"fresh": True}}
    try:
        doc = await _post(client, "/v1/scrape", body)
        rec.add(
            lane,
            began,
            kind=kind,
            status=doc["status"],
            tier=doc.get("tier"),
            timeout=_timeout(doc),
            error=(doc.get("error") or "")[:120] or None,
        )
    except httpx.HTTPError as exc:
        rec.add(lane, began, kind=kind, status="transport", tier=None, error=type(exc).__name__)


async def _lane(stop: float, work: Any) -> None:
    while time.monotonic() < stop:
        await work()


async def _health(socket_path: str, rec: Recorder, stop: float) -> None:
    async def probe() -> None:
        began = time.monotonic()
        transport = httpx.AsyncHTTPTransport(uds=socket_path)
        async with httpx.AsyncClient(transport=transport, base_url="http://hearth") as client:
            try:
                response = await client.get("/v1/health", timeout=60)
                rec.add("health", began, status=response.status_code)
            except httpx.HTTPError as exc:
                rec.add("health", began, status=type(exc).__name__)

    tasks = []
    while time.monotonic() < stop:
        tasks.append(asyncio.create_task(probe()))
        await asyncio.sleep(1)
    await asyncio.gather(*tasks)


async def _batches(
    client: httpx.AsyncClient, rec: Recorder, port: int, stop: float, every: float
) -> None:
    rng = random.Random(7)
    while time.monotonic() < stop:
        await asyncio.sleep(every)
        size = rng.randint(4, 9)
        urls = [
            f"http://b{i % 4}.localhost:{port}/page/{uuid.uuid4().hex}.html"
            f"?n={rng.randint(40, 200)}&d={rng.uniform(1, 8):.1f}"
            for i in range(size)
        ]
        began = time.monotonic()
        try:
            docs = await _post(
                client,
                "/v1/batch",
                {"cwd": Path.cwd().anchor, "urls": urls, "options": {"fresh": True}},
            )
            failed = [d for d in docs if d["status"] != "ok"]
            rec.add(
                "batch",
                began,
                pages=size,
                failed=len(failed),
                timeouts=sum(_timeout(d) for d in failed),
                errors=[(d.get("error") or d["status"])[:120] for d in failed],
            )
        except httpx.HTTPError as exc:
            rec.add("batch", began, pages=size, failed=size, error=type(exc).__name__)


async def _loadavg(rec: Recorder, stop: float) -> None:
    while time.monotonic() < stop:
        began = time.monotonic()
        rec.add("load", began, load=os.getloadavg()[0])
        await asyncio.sleep(1)


async def drive(socket_path: str, port: int, args: argparse.Namespace) -> Recorder:
    rec = Recorder()
    stop = time.monotonic() + args.seconds
    rng = random.Random(1)
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=0)
    transport = httpx.AsyncHTTPTransport(uds=socket_path, limits=limits)
    async with httpx.AsyncClient(transport=transport, base_url="http://hearth") as client:

        async def flood() -> None:
            name = uuid.uuid4().hex
            if rng.random() < args.slow_share:
                delay = rng.uniform(5, 25)
                url = f"http://flood.localhost:{port}/slow/{name}.html?d={delay:.1f}"
                await _scrape(client, rec, "flood", url, "slow")
            else:
                url = f"http://flood.localhost:{port}/missing/{name}.txt"
                await _scrape(client, rec, "flood", url, "missing")

        async def other() -> None:
            host = rng.choice(("u1", "u2"))
            delay = rng.uniform(0.5, 4)
            url = f"http://{host}.localhost:{port}/page/{uuid.uuid4().hex}.html?n=120&d={delay:.1f}"
            await _scrape(client, rec, "other", url, "page")
            await asyncio.sleep(1)

        async def heavy() -> None:
            url = f"http://h1.localhost:{port}/page/{uuid.uuid4().hex}.html?n={args.heavy_n}"
            await _scrape(client, rec, "heavy", url, "heavy")
            await asyncio.sleep(2)

        lanes = [_lane(stop, flood) for _ in range(args.flood)]
        lanes += [_lane(stop, other) for _ in range(args.other)]
        lanes += [_lane(stop, heavy) for _ in range(args.heavy)]
        await asyncio.gather(
            *lanes,
            _health(socket_path, rec, stop),
            _batches(client, rec, port, stop, args.batch_every),
            _loadavg(rec, stop),
        )
    return rec


def _pct(values: list[float], q: float) -> float | None:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * q))], 3) if ordered else None


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    health = [r["s"] for r in rows if r["lane"] == "health"]
    load = [r["load"] for r in rows if r["lane"] == "load"]
    out: dict[str, Any] = {
        "health": {
            "n": len(health),
            "p50": _pct(health, 0.5),
            "p99": _pct(health, 0.99),
            "max": max(health, default=None),
            "over_1s": sum(s > 1 for s in health),
        },
        "load": {"min": min(load, default=None), "mean": round(statistics.fmean(load), 1)}
        | {"max": max(load, default=None)}
        if load
        else {},
    }
    for lane in ("flood", "other", "heavy"):
        for kind in sorted({r["kind"] for r in rows if r["lane"] == lane}):
            picked = [r for r in rows if r["lane"] == lane and r["kind"] == kind]
            out[f"{lane}/{kind}"] = {
                "n": len(picked),
                "timeouts": sum(bool(r.get("timeout")) for r in picked),
                "statuses": dict(Counter(r["status"] for r in picked)),
                "p50": _pct([r["s"] for r in picked], 0.5),
                "p90": _pct([r["s"] for r in picked], 0.9),
            }
    batches = [r for r in rows if r["lane"] == "batch"]
    out["batch"] = {
        "n": len(batches),
        "pages": sum(r["pages"] for r in batches),
        "pages_failed": sum(r["failed"] for r in batches),
        "batches_with_failure": sum(r["failed"] > 0 for r in batches),
        "seconds": [r["s"] for r in batches],
    }
    return out


def _daemon_env(home: Path) -> dict[str, str]:
    policy = home / "machine-policy.toml"
    policy.write_text("", encoding="utf-8")
    return {
        **os.environ,
        "HEARTH_HOME": str(home),
        "HEARTH_POLICY_FILE": str(policy),
        "HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS": "true",
    }


def run(args: argparse.Namespace) -> dict[str, Any]:
    home = Path(tempfile.mkdtemp(prefix="hearth-load-", dir=args.scratch))
    env = _daemon_env(home)
    socket_path = subprocess.run(
        [
            args.daemon_python,
            "-c",
            "from hearth.config.daemon_paths import paths; print(paths().socket)",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    ).stdout.strip()
    command = [args.daemon_python, *(args.daemon_args or ["-m", "hearth.daemon"])]
    daemon = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL)
    # Busy loops stand in for the other jobs that loaded the machine on 2026-11-18.
    burners = [
        subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(args.burners)
    ]
    try:
        deadline = time.monotonic() + 30
        while not Path(socket_path).exists():
            if time.monotonic() > deadline or daemon.poll() is not None:
                raise RuntimeError("Daemon did not start")
            time.sleep(0.1)
        with load_site() as port:
            rec = asyncio.run(drive(socket_path, port, args))
    finally:
        for burner in burners:
            burner.kill()
        daemon.send_signal(signal.SIGTERM)
        try:
            daemon.wait(timeout=40)
        except subprocess.TimeoutExpired:
            daemon.kill()
    summary = {"label": args.label, "home": str(home), **summarize(rec.rows)}
    if args.out:
        Path(args.out).write_text(
            json.dumps({"summary": summary, "rows": rec.rows}), encoding="utf-8"
        )
    return summary


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seconds", type=float, default=150)
    parser.add_argument("--flood", type=int, default=16)
    parser.add_argument("--slow-share", type=float, default=0.3)
    parser.add_argument("--other", type=int, default=3)
    parser.add_argument("--heavy", type=int, default=2)
    parser.add_argument("--heavy-n", type=int, default=6000)
    parser.add_argument("--batch-every", type=float, default=12)
    parser.add_argument("--burners", type=int, default=0, help="busy-loop processes to run")
    parser.add_argument("--daemon-python", default=sys.executable)
    parser.add_argument("--daemon-args", nargs="*")
    parser.add_argument("--scratch", default=None, help="parent folder of the throwaway home")
    parser.add_argument("--label", default="run")
    parser.add_argument("--out")
    summary = run(parser.parse_args())
    log.info(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
