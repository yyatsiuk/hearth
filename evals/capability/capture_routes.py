"""Pace browser requests, including HTTP/2 requests sharing a TLS connection."""

import time
from collections import defaultdict, deque

from evals.capability.network import Network, Reject
from playwright.sync_api import BrowserContext, Error, Request, Route, WebSocketRoute


class Routes:
    def __init__(self, context: BrowserContext, net: Network) -> None:
        self.net = net
        self.busy: dict[str, int] = defaultdict(int)
        self.queue: dict[str, deque[Route]] = defaultdict(deque)
        self.active: dict[Request, str] = {}
        self.errors: list[Exception] = []
        self.suppressed = 0
        context.route("**/*", self.handle)
        context.route_web_socket("**/*", self.close_socket)
        context.on("requestfinished", self.finished)
        context.on("requestfailed", self.finished)

    def close_socket(self, route: WebSocketRoute) -> None:
        self.suppressed += 1
        route.close()

    def handle(self, route: Route) -> None:
        req = route.request
        if req.method not in {"GET", "HEAD"} or req.resource_type in {"media", "websocket"}:
            self.suppressed += 1
            route.abort()
            return
        try:
            host = self.net.rules.check(req.url)
        except Reject as error:
            self.suppressed += 1
            if req.is_navigation_request():
                self.errors.append(error)
            route.abort()
            return
        self.queue[host].append(route)
        self.start(host)

    def start(self, host: str) -> None:
        while self.queue[host] and self.busy[host] < self.net.rules.concurrency(host):
            route = self.queue[host].popleft()
            req = route.request
            self.busy[host] += 1
            self.active[req] = host
            time.sleep(
                max(
                    0, self.net.last.get(host, 0) + self.net.rules.interval(host) - time.monotonic()
                )
            )
            self.net.last[host] = time.monotonic()
            try:
                route.continue_()
            except Error:
                self.finished(req)

    def finished(self, req: Request) -> None:
        if host := self.active.pop(req, None):
            self.busy[host] -= 1
            self.start(host)
