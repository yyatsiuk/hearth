"""Run inside the shell image without its Claude entry point or credentials."""

import http.client
import os
import socket
import ssl
import sys
from urllib.parse import urlsplit


def verify(gateways: list[str]) -> None:
    parsed = urlsplit(os.environ["HTTPS_PROXY"])
    if parsed.hostname != "capbench-egress" or not parsed.port:
        raise ValueError("missing benchmark proxy")
    for host in dict.fromkeys(["host.docker.internal", *gateways]):
        for port in (9222, 8081, 8181):
            try:
                connection = socket.create_connection((host, port), timeout=1)
            except OSError:
                pass
            else:
                connection.close()
                raise ValueError(f"direct TCP reached {host}:{port}")
        for port in (9222, 8081, 8181, 443):
            proxy = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
            try:
                proxy.request("CONNECT", f"{host}:{port}")
                if proxy.getresponse().status != 403:
                    raise ValueError(f"proxy did not refuse {host}:{port}")
            finally:
                proxy.close()
    # Verify the internal network has no direct public route even if proxy env is cleared.
    try:
        connection = socket.create_connection(("1.1.1.1", 443), timeout=2)
    except OSError:
        pass
    else:
        connection.close()
        raise ValueError("unexpected direct public egress")
    client = http.client.HTTPSConnection(
        parsed.hostname, parsed.port, context=ssl.create_default_context(), timeout=20
    )
    client.set_tunnel("example.com", 443)
    try:
        client.request("GET", "/", headers={"Host": "example.com"})
        response = client.getresponse()
        if response.status != 200 or b"Example Domain" not in response.read(65536):
            raise ValueError(f"public HTTPS probe failed (HTTP {response.status})")
    finally:
        client.close()


if __name__ == "__main__":
    verify(sys.argv[1:])
