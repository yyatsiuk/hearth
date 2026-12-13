"""The relay carries a reply that arrives after its connect timeout."""

import socket
import subprocess
import sys
import threading
import time

from evals.capability.mcp_bridge import _RELAY


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _slow_upstream(port: int, delay: float) -> None:
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(1)

    def serve() -> None:
        conn, _ = server.accept()
        with conn, server:
            conn.recv(1024)
            time.sleep(delay)
            conn.sendall(b"late reply")

    threading.Thread(target=serve, daemon=True).start()


def test_a_reply_slower_than_the_connect_timeout_arrives() -> None:
    upstream, relay_port = _free_port(), _free_port()
    _slow_upstream(upstream, delay=1.5)
    relay = subprocess.Popen(
        [sys.executable, "-c", _RELAY, str(relay_port), "127.0.0.1", str(upstream), "0.5"]
    )
    try:
        for _ in range(50):
            try:
                client = socket.create_connection(("127.0.0.1", relay_port), timeout=5)
                break
            except OSError:
                time.sleep(0.1)
        with client:
            client.sendall(b"request")
            assert client.recv(1024) == b"late reply"
    finally:
        relay.kill()
        relay.wait()
