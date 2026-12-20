"""The connected tab lets a GET form navigate like a link and keeps every POST in Chrome.

Reddit answers Chrome with a visitor check that submits a hidden GET form on load
(2026-12-19); the tab's sandbox without `allow-forms` held it there and the read found no text.
"""

import shutil
import subprocess
from pathlib import Path

import playwright


def test_a_get_form_navigates_and_a_post_stays_in_the_tab() -> None:
    # The Playwright wheel includes Node on machines without a separate install.
    node = shutil.which("node") or Path(playwright.__file__).parent / "driver/node"
    script = Path(__file__).parents[1] / "support/connected_form_navigation.mjs"
    subprocess.run([node, script], check=True, capture_output=True, text=True, encoding="utf-8")
