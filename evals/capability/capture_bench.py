"""Read a page from the owner's ordinary capbench Chrome window.

The script talks to Google Chrome with AppleScript. It does not launch Chrome, attach a
debugger, or import the hearth reader. See CAPTURE-B3.md for the one click the owner makes.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from evals.capability.network import Reject
from evals.capability.shops_b3 import PageView, SpecRow

Runner = Callable[[str], str]

# JavaScript with no double quotes, so it can sit inside an AppleScript string.
_JS = r"""
(function () {
  var specs = [];
  var rows = document.querySelectorAll('tr');
  for (var i = 0; i < rows.length; i++) {
    var cells = rows[i].querySelectorAll('th,td');
    if (cells.length >= 2) {
      specs.push({label: cells[0].innerText.trim(), value: cells[1].innerText.trim()});
    }
  }
  var terms = document.querySelectorAll('dt');
  for (var j = 0; j < terms.length; j++) {
    var next = terms[j].nextElementSibling;
    if (next && next.tagName === 'DD') {
      specs.push({label: terms[j].innerText.trim(), value: next.innerText.trim()});
    }
  }
  var text = document.body ? document.body.innerText : '';
  var money = text.match(/(?:USD|EUR|GBP|\$|€|£)\s?\d[\d,]*(?:\.\d{2})?/);
  var price = null;
  var currency = null;
  if (money) {
    var raw = money[0];
    if (raw.indexOf('$') >= 0 || raw.indexOf('USD') >= 0) currency = 'USD';
    else if (raw.indexOf('€') >= 0 || raw.indexOf('EUR') >= 0) currency = 'EUR';
    else if (raw.indexOf('£') >= 0 || raw.indexOf('GBP') >= 0) currency = 'GBP';
    var number = raw.match(/\d[\d,]*(?:\.\d{2})?/);
    price = number ? number[0].replace(/,/g, '') : null;
  }
  var lower = text.toLowerCase();
  var ranged = /(?:\$|€|£)\s?\d[\d,]*(?:\.\d{2})?\s+-\s+(?:\$|€|£)/.test(text);
  return JSON.stringify({
    url: location.href,
    title: document.title,
    text: text.slice(0, 20000),
    specs: specs.slice(0, 40),
    price: price,
    currency: currency,
    needsZip: lower.indexOf('zip code') >= 0 || lower.indexOf('postal code') >= 0,
    needsLogin: lower.indexOf('sign in to read') >= 0 || lower.indexOf('sign in to continue') >= 0
      || lower.indexOf('log in to read') >= 0 || lower.indexOf('log in to continue') >= 0,
    multiVariant: lower.indexOf('select a size') >= 0 || lower.indexOf('select a color') >= 0,
    priceRange: ranged
  });
})()
""".strip()


@dataclass(frozen=True)
class PriceBracket:
    before: str
    after: str
    currency: str
    volatile: bool


def applescript(url: str) -> str:
    """Ask the front Chrome window to run the reader. The window is one the person opened."""
    asked = url.replace("\\", "\\\\").replace('"', '\\"')
    script = _JS.replace("\\", "\\\\").replace('"', '\\"')
    return (
        'tell application "Google Chrome"\n'
        'if (count of windows) is 0 then return "{\\"error\\":\\"no window\\"}"\n'
        "set theTab to active tab of front window\n"
        f'set seen to URL of theTab\nif seen does not start with "{asked}" then\n'
        'return "{\\"error\\":\\"wrong tab\\"}"\nend if\n'
        f'return execute theTab javascript "{script}"\n'
        "end tell\n"
    )


def capture_page(url: str) -> PageView:
    """The draw's capture. Tests call read_page with a stand-in runner instead."""
    return read_page(url, osascript)


def read_page(url: str, run: Runner) -> PageView:
    raw = run(applescript(url))
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise Reject("bench window did not answer") from exc
    if not isinstance(data, dict):
        raise Reject("bench window did not answer")
    if data.get("error"):
        raise ValueError(str(data["error"]))
    seen = str(data.get("url") or "")
    if not _same_page(url, seen):
        raise ValueError("wrong tab")
    return PageView(
        url=url,
        title=str(data.get("title") or ""),
        text=str(data.get("text") or ""),
        specs=_specs(data.get("specs")),
        price=_text(data.get("price")),
        currency=_text(data.get("currency")),
        needs_zip=bool(data.get("needsZip")),
        needs_login=bool(data.get("needsLogin")),
        multi_variant=bool(data.get("multiVariant")),
        price_range=bool(data.get("priceRange")),
    )


def bracket(before: PageView, after: PageView) -> PriceBracket:
    """Prices taken just before the first arm and just after the last."""
    currency = before.currency or after.currency or ""
    changed = _amount(before) != _amount(after) or (before.currency or "") != (after.currency or "")
    return PriceBracket(before.price or "", after.price or "", currency, changed)


def accepted(marked: PriceBracket) -> frozenset[str]:
    """Either captured decimal and currency stands. A difference is flagged, not dropped."""
    first = f"{marked.before} {marked.currency}".strip()
    second = f"{marked.after} {marked.currency}".strip()
    return frozenset({first, second})


def osascript(script: str) -> str:
    result = subprocess.run(
        ["osascript", "-"],  # noqa: S607 - the system AppleScript runner, not a project binary
        input=script,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise Reject("bench window did not answer")
    return result.stdout.strip()


def _same_page(asked: str, seen: str) -> bool:
    left, right = urlsplit(asked), urlsplit(seen)
    return left.netloc == right.netloc and left.path.rstrip("/") == right.path.rstrip("/")


def _specs(value: object) -> tuple[SpecRow, ...]:
    if not isinstance(value, list):
        return ()
    rows: list[SpecRow] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        label, cell = str(item.get("label") or "").strip(), str(item.get("value") or "").strip()
        if label and cell:
            rows.append(SpecRow(label, cell))
    return tuple(rows)


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _amount(page: PageView) -> str:
    return f"{page.price or ''} {page.currency or ''}".strip()
