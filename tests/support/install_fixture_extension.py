"""Install an unpacked extension persistently in the driver's fresh Chrome for Testing profile."""

import asyncio
import os
import sys
from pathlib import Path

from connected_chrome_observer import ChromeTrace
from playwright.async_api import Page, async_playwright

# The reload button on an extension card in chrome://extensions. It waits until the folder has
# loaded again and resolves with a load error when it has not
# (chrome/browser/resources/extensions/service.ts, reloadItem).
_RELOAD_CARD = """id => chrome.developerPrivate
  .reload(id, {failQuietly: true, populateErrorForUnpacked: true})
  .then(loadError => loadError ? loadError.error : null)"""


async def _reload_card(extensions: Page, extension_id: str) -> None:
    """Register the folder again through Chrome's own unpacked installer.

    Chrome 149 and later delete an extension installed with CDP at the next start (Chromium
    commit 03338921; ExtensionPrefs::CleanUpCdpInstalledExtensions). Reloading an unpacked card
    loads the folder through a new UnpackedInstaller, the installer behind "Load unpacked",
    which records it without the CDP flag. The install then survives a quit like a person's.
    The fixture driver checks that it is still there when it launches the profile again.
    """
    error = await extensions.evaluate(_RELOAD_CARD, extension_id)
    if error is not None:
        raise RuntimeError(f"Reloading the fixture extension failed: {error}")


async def install(executable: Path, profile: Path, extension: Path, extension_id: str) -> None:
    args = ["--enable-unsafe-extension-debugging", "--use-mock-keychain"]
    trace = None
    if filename := os.environ.get("HEARTH_TEST_TRACE"):
        trace = ChromeTrace(filename, "installer", extension_id)
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            profile,
            executable_path=executable,
            headless=True,
            args=args,
            ignore_default_args=["--disable-extensions"],
        )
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
            await _reload_card(extensions, extension_id)
        finally:
            await context.close()
            if trace:
                trace.ended()


if __name__ == "__main__":
    asyncio.run(install(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]))
