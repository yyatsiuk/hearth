"""`hearth unlock` and `hearth passes`: a person passes a site's check once, hearth keeps it."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Protocol

import typer

from hearth.models import Document, ScrapeOptions

if TYPE_CHECKING:
    from hearth.config import Settings
    from hearth.engine.browser.passes import Pass


class Guard(Protocol):
    """The CLI's error boundary: an expected failure becomes one line and an exit code."""

    def __call__[T](self, action: Callable[[], T]) -> T: ...


def _read(url: str) -> Document:
    from hearth.daemon.one_shot import request_sync  # noqa: PLC0415
    from hearth.daemon.schemas import ScrapeRequest  # noqa: PLC0415

    # Unlock verifies the pass in the ordinary reader. A successful paid read of a
    # check would otherwise say "nothing to unlock", or appear to validate a bad pass.
    options = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, browser_http=False)
    request = ScrapeRequest(cwd=str(Path.cwd()), url=url, options=options)
    return Document.model_validate(request_sync("POST", "/v1/scrape", request))


def _run_unlock(url: str, timeout_s: float, settings: Settings) -> int:
    # Playwright loads only for this command.
    from hearth.engine.browser.passes import PassStore  # noqa: PLC0415
    from hearth.policy.gate import PolicyGate  # noqa: PLC0415
    from hearth.unlock.plain_window import plain_window  # noqa: PLC0415
    from hearth.unlock.session import UnlockDeps, unlock  # noqa: PLC0415

    gate = PolicyGate(settings)
    deps = UnlockDeps(
        gate=gate,
        store=PassStore(),
        read=lambda target: asyncio.to_thread(_read, target),
        window=lambda target: plain_window(target, settings.browser),
        say=typer.echo,
    )
    return asyncio.run(unlock(url, timeout_s, deps))


def _when(stamp: float | None) -> str:
    if stamp is None:
        return "never"
    return datetime.fromtimestamp(stamp).astimezone().strftime("%Y-%m-%d %H:%M")


def render_passes(passes: tuple[Pass, ...]) -> str:
    if not passes:
        return "No passes stored. `hearth unlock <url>` makes one."
    lines = [f"Passes ({len(passes)}); cookie values are never shown:"]
    for item in sorted(passes, key=lambda p: p.site):
        lines.append(
            f"  {item.site} · created {_when(item.created)} · expires {_when(item.expires)}"
            f" · last used {_when(item.last_used)}"
        )
    return "\n".join(lines)


def register(app: typer.Typer, guard: Guard) -> None:
    @app.command()
    def unlock(
        url: str,
        timeout: Annotated[
            float | None,
            typer.Option(min=10, max=1800, help="Seconds to wait (default: unlock.timeout_s)"),
        ] = None,
    ) -> None:
        """Open a page in an ordinary Chrome window so you can pass its check; hearth keeps it."""
        from hearth.config import Settings  # noqa: PLC0415
        from hearth.engine.browser.passes import PassStore  # noqa: PLC0415
        from hearth.engine.urls import clean_url  # noqa: PLC0415
        from hearth.text.urls import with_https  # noqa: PLC0415

        settings = guard(Settings)
        target = clean_url(with_https(url))
        if not target or not target.startswith(("http://", "https://")):
            raise typer.BadParameter("unlock needs an http(s) URL")
        from hearth.unlock.session import display_problem  # noqa: PLC0415

        if problem := display_problem(settings):
            typer.echo(problem)
            raise typer.Exit(1)
        started = time.time()
        try:
            code = guard(
                lambda: _run_unlock(target, timeout or settings.unlock.timeout_s, settings)
            )
        except KeyboardInterrupt:
            stored = any(p.created >= started for p in PassStore().list())
            typer.echo("Cancelled." if stored else "Cancelled. Nothing was stored.")
            raise typer.Exit(1) from None
        raise typer.Exit(code)

    @app.command()
    def passes(
        forget: Annotated[
            str | None, typer.Option(help="Remove the pass for this site or URL")
        ] = None,
        forget_all: Annotated[bool, typer.Option(help="Remove every pass")] = False,
    ) -> None:
        """List the sites with a stored pass, or forget them."""
        from hearth.engine.browser.passes import PassStore  # noqa: PLC0415

        store = PassStore()
        if forget_all:
            count = guard(store.forget_all)
            typer.echo(f"Removed {count} pass(es).")
        elif forget:
            gone = guard(lambda: store.forget(forget))
            typer.echo(f"Removed: {', '.join(gone)}." if gone else f"No pass for {forget}.")
        else:
            typer.echo(render_passes(guard(store.list)))
