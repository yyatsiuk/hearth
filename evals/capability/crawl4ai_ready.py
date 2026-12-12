"""Run inside Crawl4AI with only the Python standard library."""

import http.client
import os
import sys
import time


def _endpoint_event(port: int, path: str, timeout: float) -> bool:
    headers = {
        "Accept": "text/event-stream",
        "Authorization": "Bearer " + os.environ["CRAWL4AI_API_TOKEN"],
    }
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("GET", path, headers=headers)
        with connection.getresponse() as response:
            # The stream stays open. Only read the initial MCP endpoint announcement.
            return (
                response.status == 200
                and response.headers.get_content_type() == "text/event-stream"
                and response.readline(128).strip() == b"event: endpoint"
                and response.readline(512).startswith(b"data: ")
            )
    except (OSError, http.client.HTTPException):
        # The listener can refuse or accept and stall while the worker is starting.
        return False
    finally:
        connection.close()


def wait_for_mcp(port: int, path: str, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        if _endpoint_event(port, path, min(remaining, 1.0)):
            return True
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    return False


if __name__ == "__main__":
    ready = wait_for_mcp(int(sys.argv[1]), sys.argv[2], float(sys.argv[3]))
    print("ready" if ready else "timeout")
