"""Rejected resource-filter experiment, kept outside production for reproducibility."""

from playwright.async_api import Route

from hearth.engine.browser_fetch import BrowserFetch


class MediaFilterProbe(BrowserFetch):
    async def _admit(self, route: Route) -> None:
        if route.request.resource_type in {"font", "media"}:
            await route.abort("blockedbyclient")
            return
        await super()._admit(route)
