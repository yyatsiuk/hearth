"""Read a page from the owner's ordinary capbench-gold Chrome window.

The script talks to Google Chrome with AppleScript. It does not launch Chrome, attach a
debugger, or import the hearth reader. It opens the asked URL in a new tab of the front
window, and only after that window's profile is capbench-gold. See CAPTURE-B3.md.

Chrome keeps "Allow JavaScript from Apple Events" per profile. The draw requires it on in
capbench-gold and off in every other profile, then runs a one-word script in a blank tab of
the front window. Chrome refuses that script in any other profile, so the asked page opens
only in capbench-gold, and no macOS Accessibility permission is needed.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from evals.capability.isolation import OWNER
from evals.capability.network import PoolError, Reject
from evals.capability.shops_b3 import PageView, SpecRow

Runner = Callable[[str], str]

_PROFILE = "capbench-gold"
CHROME = OWNER / "Library/Application Support/Google/Chrome"
# A blank tab of the front window runs this before the asked URL loads. Chrome answers
# error 12, "Executing JavaScript through AppleScript is turned off", in any profile where
# the setting is off (seen 2026-12-11: one of five windows ran it, four refused).
_PROBE = (
    "set theTab to make new tab at end of tabs of front window with properties "
    '{URL:"about:blank"}\n'
    "set spins to 0\n"
    "repeat while loading of theTab is true and spins < 10\n"
    "delay 0.2\n"
    "set spins to spins + 1\n"
    "end repeat\n"
    'set probe to ""\n'
    "try\n"
    "set probe to execute theTab javascript \"'gold'\"\n"
    "end try\n"
    'if probe is not "gold" then\n'
    "close theTab\n"
    'return "{\\"error\\":\\"wrong profile\\"}"\n'
    "end if\n"
)
# A missing or wrong window says nothing about the page, so it stops the draw instead of
# rejecting the candidate: a resumed draw replays every rejection (pilot 2026-12-10).
_WINDOW = frozenset({"no window", "wrong profile", "bench window did not answer"})
_RETRY = _WINDOW | {"wrong tab"}

# The price is the structured offer only. A banner amount is not the item price.
_JS = r"""
(function () {
  function offerOf(node) {
    if (!node || typeof node !== 'object') return null;
    if (Object.prototype.toString.call(node) === '[object Array]') {
      for (var i = 0; i < node.length; i++) {
        var found = offerOf(node[i]);
        if (found) return found;
      }
      return null;
    }
    var kind = node['@type'];
    var offer = kind === 'Offer' || (typeof kind === 'string' && kind.indexOf('Offer') >= 0);
    if (offer && node.price != null && node.priceCurrency) return node;
    return node.offers ? offerOf(node.offers) : null;
  }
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
  var price = null;
  var currency = null;
  var scripts = document.querySelectorAll('script[type="application/ld+json"]');
  for (var s = 0; s < scripts.length && !price; s++) {
    try {
      var offer = offerOf(JSON.parse(scripts[s].textContent || 'null'));
      if (offer) {
        price = String(offer.price).replace(/,/g, '');
        currency = String(offer.priceCurrency);
      }
    } catch (ignore) {}
  }
  if (!price) {
    var node = document.querySelector('[itemprop="price"]');
    var unit = document.querySelector('[itemprop="priceCurrency"]');
    if (node && unit) {
      price = node.getAttribute('content') || node.innerText.trim();
      currency = unit.getAttribute('content') || unit.innerText.trim();
    }
  }
  var text = document.body ? document.body.innerText : '';
  var lower = text.toLowerCase();
  var links = [];
  var anchors = document.querySelectorAll('a[href]');
  for (var a = 0; a < anchors.length && links.length < 80; a++) links.push(anchors[a].href);
  var ranged = /(?:\$|€|£)\s?\d[\d,]*(?:\.\d{2})?\s+-\s+(?:\$|€|£)/.test(text);
  var visitor = lower.indexOf('just a moment') >= 0 || lower.indexOf('verify you are human') >= 0
    || lower.indexOf('checking your browser') >= 0
    || lower.indexOf('enable javascript and cookies') >= 0;
  return JSON.stringify({
    url: location.href,
    title: document.title,
    text: text.slice(0, 20000),
    specs: specs.slice(0, 40),
    links: links,
    price: price,
    currency: currency,
    needsZip: lower.indexOf('zip code') >= 0 || lower.indexOf('postal code') >= 0,
    needsLogin: lower.indexOf('sign in to read') >= 0 || lower.indexOf('sign in to continue') >= 0
      || lower.indexOf('log in to read') >= 0 || lower.indexOf('log in to continue') >= 0,
    multiVariant: lower.indexOf('select a size') >= 0 || lower.indexOf('select a color') >= 0,
    priceRange: ranged,
    visitorCheck: visitor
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
    """Open the URL in a new tab of the front window, after Chrome proves its profile."""
    asked = url.replace("\\", "\\\\").replace('"', '\\"')
    script = _JS.replace("\\", "\\\\").replace('"', '\\"')
    return (
        'tell application "Google Chrome"\n'
        'if (count of windows) is 0 then return "{\\"error\\":\\"no window\\"}"\n'
        + _PROBE
        + f'set URL of theTab to "{asked}"\n'
        "set spins to 0\n"
        "repeat while loading of theTab is true and spins < 20\n"
        "delay 0.5\n"
        "set spins to spins + 1\n"
        "end repeat\n"
        "set seen to URL of theTab\n"
        f'if seen does not start with "{asked}" then\n'
        "close theTab\n"
        'return "{\\"error\\":\\"wrong tab\\"}"\nend if\n'
        f'set payload to execute theTab javascript "{script}"\n'
        "close theTab\n"
        "return payload\n"
        "end tell\n"
    )


def capture_page(url: str) -> PageView:
    """The draw's capture. Tests call read_page with a stand-in runner instead."""
    require_only_gold(CHROME)
    return read_page(url, osascript)


def require_only_gold(chrome: Path) -> None:
    """Stop the draw unless capbench-gold is the one profile that lets AppleScript run pages.

    Profiles are named by folder, not display name, so the log carries no personal name.
    """
    cache = (
        json.loads((chrome / "Local State").read_text()).get("profile", {}).get("info_cache", {})
    )
    gold = [folder for folder, entry in cache.items() if entry.get("name") == _PROFILE]
    if len(gold) != 1:
        raise PoolError(f"no Chrome profile named {_PROFILE}; see SETUP-B3.md and resume the draw")
    allowing = sorted(folder for folder in cache if _allows_apple_events(chrome / folder))
    if gold[0] not in allowing:
        raise PoolError(
            f"Allow JavaScript from Apple Events is off in {_PROFILE}; turn it on there "
            "(View, Developer) and resume the same draw"
        )
    others = [folder for folder in allowing if folder != gold[0]]
    if others:
        raise PoolError(
            f"Allow JavaScript from Apple Events is on in Chrome profile {', '.join(others)}; "
            f"only {_PROFILE} may allow it. Turn it off there and resume the same draw"
        )


def _allows_apple_events(profile: Path) -> bool:
    try:
        prefs = json.loads((profile / "Preferences").read_text())
    except (OSError, json.JSONDecodeError):
        return False
    return prefs.get("browser", {}).get("allow_javascript_apple_events") is True


def read_page(url: str, run: Runner) -> PageView:
    """Read twice at most. A wrong tab rejects the candidate; a window problem stops the draw."""
    reason = "bench window did not answer"
    for _attempt in range(2):
        try:
            return _read_once(url, run)
        except Reject as error:
            reason = str(error)
            if reason not in _RETRY:
                raise
    if reason in _WINDOW and not _window_answers(run):
        raise PoolError(f"{_PROFILE} window: {reason}; open it and resume the same draw")
    raise Reject(reason)


def _window_answers(run: Runner) -> bool:
    """The gold window answers a check that opens no page, so a failed read was the page's."""
    try:
        data = json.loads(run(window_check()))
    except (Reject, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and data.get("window") == "ok"


def window_check() -> str:
    """The profile proof from applescript(), on a blank tab that is closed again."""
    return (
        'tell application "Google Chrome"\n'
        'if (count of windows) is 0 then return "{\\"error\\":\\"no window\\"}"\n'
        + _PROBE
        + "close theTab\n"
        'return "{\\"window\\":\\"ok\\"}"\n'
        "end tell\n"
    )


def _read_once(url: str, run: Runner) -> PageView:
    raw = run(applescript(url))
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise Reject("bench window did not answer") from exc
    if not isinstance(data, dict):
        raise Reject("bench window did not answer")
    if data.get("error"):
        raise Reject(str(data["error"]))
    if data.get("visitorCheck"):
        raise Reject("visitor check")
    seen = str(data.get("url") or "")
    if not _same_page(url, seen):
        raise Reject("wrong tab")
    return PageView(
        url=url,
        title=str(data.get("title") or ""),
        text=str(data.get("text") or ""),
        specs=_specs(data.get("specs")),
        links=_links(data.get("links")),
        price=_text(data.get("price")),
        currency=_text(data.get("currency")),
        needs_zip=bool(data.get("needsZip")),
        needs_login=bool(data.get("needsLogin")),
        multi_variant=bool(data.get("multiVariant")),
        price_range=bool(data.get("priceRange")),
        visitor_check=bool(data.get("visitorCheck")),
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


def _links(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in value if isinstance(item, str) and item)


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
