"""Install an unpacked extension persistently in the driver's fresh Chrome for Testing profile."""

import asyncio
import os
import sys
from pathlib import Path

from connected_chrome_observer import ChromeTrace
from playwright.async_api import async_playwright


async def install(executable: Path, profile: Path, extension: Path, extension_id: str) -> None:
    args = ["--enable-unsafe-extension-debugging", "--use-mock-keychain"]
    trace = None
    if filename := os.environ.get("HEARTH_TEST_TRACE"):
        trace = ChromeTrace(filename, "installer", extension_id)
        args.extend(
            [
                "--enable-logging",
                f"--log-file={trace.path.parent}/connected-chrome-{trace.session}.log",
            ]
        )
        trace.record("chrome-launch")
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            profile,
            executable_path=executable,
            headless=True,
            args=args,
            ignore_default_args=["--disable-extensions"],
        )
        pipe = None
        try:
            assert context.browser
            pipe = (
                await trace.observe(context.browser)
                if trace
                else await context.browser.new_browser_cdp_session()
            )
            extensions = context.pages[0]
            await extensions.goto("chrome://extensions/")
            developer_mode = extensions.locator("#devMode")
            if not await developer_mode.evaluate("toggle => toggle.checked"):
                await developer_mode.click()
            loaded = await pipe.send("Extensions.loadUnpacked", {"path": str(extension)})
            assert loaded["id"] == extension_id
        finally:
            try:
                if trace and pipe:
                    await trace.snapshot(pipe, "chrome-closing")
            finally:
                await context.close()
                if trace:
                    trace.ended()


if __name__ == "__main__":
    asyncio.run(install(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]))
