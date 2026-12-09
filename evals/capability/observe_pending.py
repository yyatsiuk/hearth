"""Record a person's logged-out observations for pages that wait under `manual/*.pending.json`.

Each request names a URL and the response file the capture expects. For each one this opens the
URL in a private Chrome window. The person copies the page (Cmd-A, Cmd-C) and picks what they
saw. The helper then writes the response with its capture time, the copied text, the first
heading, the visible links and any code blocks. It never signs in and never passes a check.

    uv run python -m evals.capability.observe_pending --private <draw folder>
"""

import argparse
import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from evals.neutral.sample import write_private

# Key -> (outcome, cause), as capture_manual.observe accepts them.
CHOICES = {
    "r": ("readable", ""),
    "l": ("walled", "login"),
    "p": ("walled", "paywall"),
    "v": ("visitor_check", ""),
    "g": ("gone", ""),
    "n": ("no_fact", ""),
}
MENU = """What does the private window show?
  r  the page and its content (readable)
  l  a login wall
  p  a paywall
  v  a visitor check ("verify you are human"); do not solve it
  g  gone: not found, removed or an error page
  n  readable, but nothing on it could be checked
> """
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


@dataclass(frozen=True)
class Copied:
    text: str
    heading: str
    links: tuple[str, ...]
    code: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Ui:
    open_private: Callable[[str], None]
    clipboard: Callable[[], tuple[str, str]]  # (plain text, HTML)
    title: Callable[[], str]
    ask: Callable[[str], str]
    say: Callable[[str], None]
    now: Callable[[], datetime] = lambda: datetime.now(UTC)


class _Page(HTMLParser):
    """The first h1, absolute http(s) links and <pre> blocks under their nearest heading."""

    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.h1 = ""
        self.links: list[str] = []
        self.code: list[tuple[str, str]] = []
        self._heading: list[str] | None = None
        self._heading_tag = ""
        self._last_heading = ""
        self._pre: list[str] | None = None
        self._pre_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in HEADINGS and self._heading is None:
            self._heading, self._heading_tag = [], tag
        elif tag == "pre":
            self._pre_depth += 1
            if self._pre is None:
                self._pre = []
        elif tag == "a":
            href = dict(attrs).get("href")
            link = urljoin(self.base, href) if href else ""
            if urlsplit(link).scheme in {"http", "https"} and link not in self.links:
                self.links.append(link)

    def handle_endtag(self, tag: str) -> None:
        if tag == self._heading_tag and self._heading is not None:
            text = " ".join("".join(self._heading).split())
            self._last_heading = text
            if tag == "h1" and not self.h1:
                self.h1 = text
            self._heading, self._heading_tag = None, ""
        elif tag == "pre" and self._pre is not None:
            self._pre_depth -= 1
            if self._pre_depth == 0:
                block = "".join(self._pre)
                if block.strip():
                    self.code.append((self._last_heading, block))
                self._pre = None

    def handle_data(self, data: str) -> None:
        if self._heading is not None:
            self._heading.append(data)
        if self._pre is not None:
            self._pre.append(data)


def read_copy(url: str, text: str, html: str) -> Copied:
    page = _Page(url)
    page.feed(html)
    page.close()
    return Copied(text, page.h1, tuple(page.links), tuple(page.code))


def clipboard_html(osascript_output: str) -> str:
    """Decode `the clipboard as «class HTML»`, which AppleScript prints as «data HTML<hex>»."""
    raw = osascript_output.strip()
    prefix = "«data HTML"
    if not (raw.startswith(prefix) and raw.endswith("»")):
        return ""
    try:
        return bytes.fromhex(raw[len(prefix) : -1]).decode("utf-8", "replace")
    except ValueError:
        return ""


def waiting(manual: Path) -> list[tuple[Path, dict[str, Any]]]:
    rows = []
    for request in sorted(manual.glob("*.pending.json")):
        req = json.loads(request.read_text())
        if not (manual / req["response"]).is_file():
            rows.append((request, req))
    return rows


def _choose(ui: Ui) -> tuple[str, str]:
    while (key := ui.ask(MENU).strip().lower()) not in CHOICES:
        ui.say("Type one letter from the list.")
    return CHOICES[key]


def _copy(ui: Ui, before: str, required: bool) -> tuple[str, str, datetime]:
    while True:
        ui.ask("In that window press Cmd-A, then Cmd-C. Then press Enter here. ")
        text, html = ui.clipboard()
        when = ui.now()
        if text.strip() and text != before:
            return text, html, when
        if not required:
            return "", "", when
        ui.say("The clipboard has not changed. Copy the page in the private window first.")


def observe_one(manual: Path, req: dict[str, Any], ui: Ui) -> bool:
    url = req["url"]
    ui.say(f"\nURL: {url}\nWhy a person is needed: {req.get('reason', 'review')}")
    before, _ = ui.clipboard()
    ui.open_private(url)
    outcome, cause = _choose(ui)
    text, html, when = _copy(ui, before, required=outcome != "visitor_check")
    copied = read_copy(url, text, html)
    title = ui.title()
    ui.say(
        f"Copied {len(text):,} characters, {len(copied.links)} links, {len(copied.code)} code "
        f"blocks. Title: {title or '(none)'}. Heading: {copied.heading or '(none)'}."
    )
    if ui.ask("Save this observation? [Y/n] ").strip().lower().startswith("n"):
        ui.say("Not saved. Run the helper again to redo this page.")
        return False
    record = {
        "url": url,
        "captured_at": when.isoformat(),
        "outcome": outcome,
        "text": text,
        "title": title,
        "heading": copied.heading,
        "links": list(copied.links),
        "code": [list(pair) for pair in copied.code],
    }
    if cause:
        record["cause"] = cause
    write_private(manual / req["response"], json.dumps(record).encode())
    ui.say("Saved.")
    return True


def run(private: Path, ui: Ui) -> int:
    rows = waiting(private / "manual")
    if not rows:
        ui.say("No page waits for you.")
        return 0
    ui.say(f"{len(rows)} page(s) wait for an ordinary logged-out look. Do not sign in.")
    saved = 0
    for n, (_, req) in enumerate(rows, 1):
        ui.say(f"\nPage {n} of {len(rows)}")
        saved += observe_one(private / "manual", req, ui)
    ui.say(f"\nSaved {saved} of {len(rows)}. The benchmark reads them at its next retry.")
    return saved


def _osascript(script: str) -> str:
    # Fixed macOS tools; the only variable argument is a URL or a script this module wrote.
    done = subprocess.run(  # noqa: S603
        ["osascript", "-e", script],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    return done.stdout if done.returncode == 0 else ""


def _mac_ui() -> Ui:
    def open_private(url: str) -> None:
        subprocess.run(  # noqa: S603
            ["open", "-na", "Google Chrome", "--args", "--incognito", url],  # noqa: S607
            check=True,
        )

    def clipboard() -> tuple[str, str]:
        text = subprocess.run(
            ["pbpaste"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        return text, clipboard_html(_osascript("the clipboard as «class HTML»"))

    def title() -> str:
        return _osascript(
            'tell application "Google Chrome" to get title of active tab of front window'
        ).strip()

    return Ui(open_private, clipboard, title, input, print)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Record logged-out observations for waiting pages."
    )
    parser.add_argument("--private", required=True, type=Path, help="the private draw folder")
    parser.add_argument("--count", action="store_true", help="print only how many pages wait")
    args = parser.parse_args()
    if args.count:
        print(len(waiting(args.private / "manual")))
        return
    run(args.private, _mac_ui())


if __name__ == "__main__":
    main()
