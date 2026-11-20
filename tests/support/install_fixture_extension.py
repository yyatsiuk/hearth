"""Install an unpacked extension persistently in the driver's fresh Chrome for Testing profile."""

import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright


async def install(executable: Path, profile: Path, extension: Path, extension_id: str) -> None:
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            profile,
            executable_path=executable,
            headless=True,
            args=["--enable-unsafe-extension-debugging", "--use-mock-keychain"],
            ignore_default_args=["--disable-extensions"],
        )
        try:
            extensions = context.pages[0]
            await extensions.goto("chrome://extensions/")
            developer_mode = extensions.locator("#devMode")
            if not await developer_mode.evaluate("toggle => toggle.checked"):
                await developer_mode.click()
            assert context.browser
            pipe = await context.browser.new_browser_cdp_session()
            loaded = await pipe.send("Extensions.loadUnpacked", {"path": str(extension)})
            assert loaded["id"] == extension_id
        finally:
            await context.close()


if __name__ == "__main__":
    asyncio.run(install(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]))
