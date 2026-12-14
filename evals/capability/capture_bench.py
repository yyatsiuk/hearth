"""Read a page from the owner's ordinary capbench-gold Chrome window.

The script uses JavaScript for Automation (JXA) to talk to the running Chrome. If needed,
it asks that instance for a blank gold window, then restores focus. See CAPTURE-B3.md.

Chrome keeps "Allow JavaScript from Apple Events" per profile. The draw requires it on in
capbench-gold and off in every other profile. A one-word script run in each window's active
tab finds the window where Chrome runs it, and every read runs it again first. Chrome
refuses it in any other profile, so the page opens only in capbench-gold.

The capture never opens a tab or sets a URL through Apple events. On 2026-12-11 both brought
Chrome to the front over the owner's work, while running a page script did not. The page
script navigates the gold tab itself, and the tab returns to about:blank after each read.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import psutil
from evals.capability.isolation import OWNER
from evals.capability.network import PoolError, Reject
from evals.capability.playwright_arm import profile_directory
from evals.capability.shops_b3 import PageView, SpecRow

Runner = Callable[[str], str]

_PROFILE = "capbench-gold"
CHROME = OWNER / "Library/Application Support/Google/Chrome"
_CHROME_BINARY = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
_OPEN_TIMEOUT_S = 20
_IDLE_S = 120.0
_IDLE_POLL_S = 15.0
_FRONTMOST = """
function run() {
  return Application("System Events").applicationProcesses.whose({frontmost: true})[0].unixId();
}
"""
# Two Chrome instances on 2026-12-12: AppleScript by name, bundle id and path all saw
# 0 windows. Scripting Bridge saw 5 by main PID and couldn't resolve the second PID.
# Prefer that PID if it can execute the probe. JXA by name saw 5 and returned "gold",
# so it is also the fallback. Never switch applications after starting navigation.
# Restoring a minimized window or opening one can bring Chrome forward. Both wait until the
# owner has not touched the keyboard or mouse for _IDLE_S, so nothing moves while he works.
_PROBE = """
const RESTORE = false;
function probe(pid, wanted) {
  let windows, ids;
  if (pid) {
    ObjC.import("ScriptingBridge");
    const chrome = $.SBApplication.applicationWithProcessIdentifier(pid);
    windows = chrome.valueForKey("windows");
    ids = ObjC.deepUnwrap(windows.valueForKey("id"));
  } else {
    const chrome = Application("Google Chrome");
    if (!chrome.running()) return {error: "no window"};
    windows = chrome.windows;
    ids = windows.id();
  }
  for (const key of ids) {
    const id = Number(key);
    if (wanted !== undefined && id !== wanted) continue;
    try {
      const win = pid ? windows.objectWithID($(key)) : windows.byId(id);
      const mode = pid ? ObjC.unwrap(win.valueForKey("mode")) : win.mode();
      if (mode !== "normal") continue;
      const tab = pid ? win.valueForKey("activeTab") : win.activeTab;
      const execute = pid
        ? source => ObjC.unwrap(tab.executeJavascript(source))
        : source => tab.execute({javascript: source});
      if (execute("'gold'") === "gold") {
        // Only restore a proven gold window. It can be minimized between cached reads.
        const minimized = pid ? ObjC.unwrap(win.valueForKey("minimized")) : win.minimized();
        if (minimized) {
          if (!RESTORE) return {error: "minimized"};
          if (pid) win.setValueForKey($(false), "minimized");
          else win.minimized = false;
          for (let i = 0; i < 10 && execute("document.visibilityState") !== "visible"; i++) {
            delay(0.1);
          }
        }
        return {id, pid, tab, execute};
      }
    } catch (error) {
      // Chrome refuses the probe in profiles with JavaScript from Apple Events off.
    }
    if (wanted !== undefined) return {error: "wrong profile"};
  }
  return {error: "no window"};
}

function goldTab(argv, wanted) {
  if (argv.length) {
    try {
      const result = probe(Number(argv[0]), wanted);
      if (!result.error) return result;
    } catch (error) {
      // The PID can disappear or fail to resolve through Scripting Bridge.
    }
  }
  return probe(null, wanted);
}
"""
# Chrome's own "front window" is not the window the owner last clicked: on 2026-12-11 it
# stayed a full-screen window after capbench-gold was clicked, and the draw stopped. The
# capture therefore names its window by id and never depends on what is in front.
_FOUND: dict[str, int] = {}
# A missing or wrong window says nothing about the page, so it stops the draw instead of
# rejecting the candidate: a resumed draw replays every rejection (pilot 2026-12-10).
_WINDOW = frozenset({"no window", "wrong profile", "bench window did not answer", "minimized"})
# A hidden gold tab is not what a person sees: on 2026-12-11 Home Depot served its error page
# to the hidden capbench-gold tab and the real product page, price included, once the window
# was on screen. Reading hidden would log those error pages as rejected candidates. Chrome
# started with --disable-backgrounding-occluded-windows keeps a covered or locked window visible.
_HIDDEN = "gold window hidden"
# Shops load specification tables and offers only when scrolled into view: a Home Depot
# product page showed 0 table rows on load and 21 after two scrolls to the bottom.
_SCROLL = "window.scrollTo(0, document.body.scrollHeight)"
# A person opens a collapsed Specifications section to read it. Target keeps its rows in an
# accordion that is empty until opened (2026-12-11), so the capture clicks at most three
# collapsed controls whose label names specifications, and waits for them to open.
_OPEN_SPECS = (
    "(function(){var n=0;var c=document.querySelectorAll('[aria-expanded=false]');"
    "for(var i=0;i<c.length&&n<3;i++){if(/specification/i.test(c[i].innerText||'')){"
    "c[i].click();n++}}return n})()"
)
# W1's second cycle also opens a closed Details, Product details, Features or Specifications
# control that has no aria-expanded: a closed <details>, an unselected tab, or a button whose
# controlled region or next block is empty or hidden. An open one is left as it is, since a
# click would close it, and a link that leaves the page is never clicked (PROTOCOL-3).
_OPEN_WIDE = r"""
(function(){
  var re = new RegExp('^(product |item |technical |full )?(specifications?|specs|details|features)'
    + '( *(&|and) *(specifications?|specs|details|care|features|benefits|dimensions))?$', 'i');
  function shown(el){ return !!(el && el.getClientRects().length && (el.innerText || '').trim()); }
  var n = 0;
  var c = document.querySelectorAll(
    'button,summary,[role=button],[role=tab],[aria-expanded],[aria-controls]');
  for (var i = 0; i < c.length && n < 4; i++) {
    var el = c[i];
    var t = (el.innerText || '').replace(/\s+/g, ' ').trim().replace(/[^A-Za-z&)]+$/, '').trim();
    if (!t || t.length > 60 || !re.test(t) || !el.getClientRects().length) continue;
    if (el.getAttribute('aria-expanded') === 'true') continue;
    if (el.getAttribute('aria-selected') === 'true') continue;
    var href = el.tagName === 'A' ? (el.getAttribute('href') || '') : '#';
    if (href && href.charAt(0) !== '#') continue;
    if (el.tagName === 'BUTTON' && el.type === 'submit' && el.form) continue;
    if (el.tagName === 'SUMMARY') {
      if (el.parentElement && el.parentElement.open) continue;
    } else if (el.getAttribute('aria-expanded') !== 'false' && el.getAttribute('role') !== 'tab') {
      var ctl = el.getAttribute('aria-controls');
      var region = ctl ? document.getElementById(ctl) : el.nextElementSibling ||
        (el.parentElement && el.parentElement.nextElementSibling);
      if (shown(region)) continue;
    }
    el.click();
    n++;
  }
  return n;
})()
""".strip()
_RETRY = _WINDOW | {"wrong tab"}

# The price is the structured offer only. A banner amount is not the item price.
_JS_TEMPLATE = r"""
(function () {
  var WIDE = false;
  // Counts of the rows each wide pattern added, for the draw's own checks. No page text.
  var wideStats = {};
  // W1's second cycle (PROTOCOL-3, 2026-12-13). Rows the first extractor missed, read only from
  // text a person sees on the page: a hidden element's innerText is skipped, and nothing comes
  // from JSON-LD. A label the first extractor already found is not added again, and a label
  // seen with two values is dropped, so a chosen label names one row.
  function shown(el) {
    return !!(el && el.getClientRects && el.getClientRects().length);
  }
  function classOf(el) {
    var cls = el && el.getAttribute ? el.getAttribute('class') : '';
    return cls || '';
  }
  var SPEC_HEAD = new RegExp(
    '^(product |item |technical |full )?'
    + '(specifications?|specs|details|features|information|description|highlights)'
    + '( *(&|and) *(specifications?|specs|details|care|features|benefits|dimensions))?$', 'i');
  function headText(el) {
    var t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    return t.replace(/[^A-Za-z&)]+$/, '').trim();
  }
  function wideSpecs(first) {
    var have = {};
    for (var f = 0; f < first.length; f++) have[first[f].label] = true;
    var order = [];
    var value = {};
    function add(label, cell) {
      label = (label || '').trim();
      cell = (cell || '').trim();
      if (label.charAt(label.length - 1) === ':') label = label.slice(0, -1).trim();
      if (!label || !cell || label.length > 60 || cell.length > 200) return false;
      if (label.indexOf('\n') >= 0 || cell.indexOf('\n') >= 0) return false;
      if (!/[A-Za-z]/.test(label) || label === cell || have[label]) return false;
      if (!(label in value)) {
        order.push(label);
        value[label] = cell;
      } else if (value[label] !== cell) {
        value[label] = null;
      }
      return true;
    }
    function pair(a, b, kind) {
      if (shown(a) && shown(b) && add(a.innerText, b.innerText)) {
        wideStats[kind] = (wideStats[kind] || 0) + 1;
      }
    }
    // 1. A label element beside a value element, named by their classes.
    var marked = document.querySelectorAll('[class]');
    for (var i = 0; i < marked.length; i++) {
      if (!/label|key|name|term|attr|propert/i.test(classOf(marked[i]))) continue;
      var sib = marked[i].nextElementSibling;
      if (!sib || !/value|desc|data|detail|content/i.test(classOf(sib))) continue;
      pair(marked[i], sib, 'classes');
    }
    // 2. ARIA grids: a rowheader and a cell, or a row of exactly two cells.
    var arows = document.querySelectorAll('[role=row]');
    for (var r = 0; r < arows.length; r++) {
      var head = arows[r].querySelector('[role=rowheader],[role=columnheader]');
      var cells = arows[r].querySelectorAll('[role=cell],[role=gridcell]');
      if (head && cells.length >= 1) pair(head, cells[0], 'aria');
      else if (!head && cells.length === 2) pair(cells[0], cells[1], 'aria');
    }
    // 3. Inside a section headed Specifications, Details, Product details, Features,
    // Description or Highlights: "Label: value" lines, and the innermost elements whose shown
    // text is exactly two lines, a label above its value (Walmart and Total Wine, 2026-12-13).
    var regions = specRegions();
    wideStats.regions = regions.length;
    for (var g = 0; g < regions.length; g++) {
      var lines = (regions[g].innerText || '').split('\n');
      for (var l = 0; l < lines.length; l++) {
        var line = lines[l].trim();
        var cut = line.indexOf(':');
        if (cut < 1 || cut > 60) continue;
        var name = line.slice(0, cut).trim();
        if (name.split(/\s+/).length > 6 || /https?$/i.test(name)) continue;
        if (add(name, line.slice(cut + 1))) wideStats.lines = (wideStats.lines || 0) + 1;
      }
      var inner = regions[g].querySelectorAll('*');
      for (var k = 0; k < inner.length && k < 3000; k++) {
        var two = twoLines(inner[k]);
        if (two && add(two[0], two[1])) wideStats.twoLine = (wideStats.twoLine || 0) + 1;
        var alt = alternating(inner[k]);
        for (var x = 0; x < alt.length; x += 2) pair(alt[x], alt[x + 1], 'alternating');
      }
    }
    var rows = [];
    for (var o = 0; o < order.length && rows.length < 40; o++) {
      if (value[order[o]] !== null) rows.push({label: order[o], value: value[order[o]]});
    }
    wideStats.rows = rows.length;
    return rows;
  }
  // A flat list of label and value elements whose tags and classes alternate, as in
  // <span class=k>Country</span><a class=v>USA</a><span class=k>Region</span>... (Total Wine).
  function alternating(el) {
    var kids = el.children;
    if (kids.length < 4 || kids.length % 2 || kids.length > 80) return [];
    function sig(node) { return node.tagName + '.' + classOf(node); }
    if (sig(kids[0]) === sig(kids[1])) return [];
    for (var a = 0; a < kids.length; a++) {
      var text = (kids[a].innerText || '').trim();
      if (sig(kids[a]) !== sig(kids[a % 2]) || !text || text.indexOf('\n') >= 0) return [];
    }
    return Array.prototype.slice.call(kids);
  }
  function twoLines(el) {
    var whole = (el.innerText || '').trim();
    if (!whole || whole.length > 260 || !shown(el)) return null;
    var parts = whole.split('\n');
    var kept = [];
    for (var p = 0; p < parts.length; p++) if (parts[p].trim()) kept.push(parts[p].trim());
    if (kept.length !== 2) return null;
    // A wrapper around the same two lines: its child is the row.
    for (var c = 0; c < el.children.length; c++) {
      if ((el.children[c].innerText || '').trim() === whole) return null;
    }
    var colon = kept[0].indexOf(':');
    if (colon >= 0 && colon < kept[0].length - 1) return null;
    return kept;
  }
  function headMatch(el) {
    return (el.textContent || '').length <= 80 && SPEC_HEAD.test(headText(el));
  }
  function specRegions() {
    var found = [];
    var heads = document.querySelectorAll(
      'h1,h2,h3,h4,h5,h6,[role=heading],button,summary,[role=tab],[aria-controls],legend,'
      + 'strong,b,span,p,div,a'
    );
    for (var h = 0; h < heads.length && found.length < 30; h++) {
      var el = heads[h];
      if (!shown(el) || !headMatch(el)) continue;
      // Only the innermost element that carries the heading.
      var inner = false;
      for (var c = 0; c < el.children.length && !inner; c++) inner = headMatch(el.children[c]);
      if (inner) continue;
      var ctl = el.getAttribute('aria-controls');
      var target = ctl ? document.getElementById(ctl) : null;
      var holder = el.closest('details');
      var picked = [];
      if (target && shown(target)) {
        picked.push(target);
      } else if (holder && holder.open) {
        picked.push(holder);
      } else {
        // The content after the heading: the next siblings of the heading or of an ancestor.
        for (var node = el, up = 0; node && up < 4 && !picked.length; up++) {
          for (var s = node.nextElementSibling; s && picked.length < 3; s = s.nextElementSibling) {
            if (shown(s) && (s.innerText || '').trim()) picked.push(s);
          }
          node = node.parentElement;
        }
      }
      for (var q = 0; q < picked.length; q++) {
        var size = (picked[q].innerText || '').length;
        if (size <= 20000 && found.indexOf(picked[q]) < 0) found.push(picked[q]);
      }
    }
    return found;
  }
  // Distinct links, those outside menus, headers and footers first.
  function wideLinks(anchors) {
    var seen = {};
    var inside = [];
    var outside = [];
    for (var w = 0; w < anchors.length; w++) {
      var href = anchors[w].href;
      if (!/^https?:/i.test(href) || seen[href]) continue;
      seen[href] = true;
      var menu = anchors[w].closest(
        'nav,header,footer,[role=navigation],[role=menu],[role=banner]');
      (menu ? outside : inside).push(href);
    }
    return inside.concat(outside).slice(0, 400);
  }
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
  // Bold label rows: <b>Label</b>: value and <b>Label:</b> value (Target, 2026-12-11).
  var bolds = document.querySelectorAll('b,strong');
  for (var k = 0; k < bolds.length; k++) {
    var holder = bolds[k].parentElement;
    var label = (bolds[k].innerText || '').trim();
    var whole = holder ? (holder.innerText || '').trim() : '';
    if (!label || label.length > 60 || whole.indexOf(label) !== 0) continue;
    var rest = whole.slice(label.length).trim();
    if (label.charAt(label.length - 1) === ':') {
      label = label.slice(0, -1).trim();
    } else if (rest.charAt(0) === ':') {
      rest = rest.slice(1).trim();
    } else {
      continue;
    }
    if (label && rest && rest.length <= 200 && rest.indexOf('\n') < 0) {
      specs.push({label: label, value: rest});
    }
  }
  // Plain "Label: value" list items under a Specifications heading (Academy, 2026-12-12).
  function underSpecHeading(node) {
    for (var up = 0; node && up < 5; up++, node = node.parentElement) {
      var prev = node.previousElementSibling;
      for (var back = 0; prev && back < 3; back++, prev = prev.previousElementSibling) {
        var head = (prev.innerText || '').trim();
        if (head.length <= 60 && /specification/i.test(head)) return true;
      }
    }
    return false;
  }
  var lists = document.querySelectorAll('ul,ol');
  for (var m = 0; m < lists.length; m++) {
    if (!underSpecHeading(lists[m])) continue;
    var items = lists[m].children;
    for (var n = 0; n < items.length; n++) {
      if (items[n].tagName !== 'LI' || items[n].querySelector('b,strong')) continue;
      var line = (items[n].innerText || '').trim();
      var cut = line.indexOf(':');
      if (cut < 1 || cut > 60 || line.indexOf('\n') >= 0) continue;
      var name = line.slice(0, cut).trim();
      var val = line.slice(cut + 1).trim();
      if (name && val && val.length <= 200) specs.push({label: name, value: val});
    }
  }
  specs = specs.slice(0, 40);
  if (WIDE) specs = specs.concat(wideSpecs(specs));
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
  if (WIDE) {
    links = wideLinks(anchors);
  } else {
    for (var a = 0; a < anchors.length && links.length < 80; a++) links.push(anchors[a].href);
  }
  var ranged = /(?:\$|€|£)\s?\d[\d,]*(?:\.\d{2})?\s+-\s+(?:\$|€|£)/.test(text);
  var visitor = lower.indexOf('just a moment') >= 0 || lower.indexOf('verify you are human') >= 0
    || lower.indexOf('checking your browser') >= 0
    || lower.indexOf('enable javascript and cookies') >= 0;
  return JSON.stringify({
    url: location.href,
    title: document.title,
    text: text.slice(0, 20000),
    specs: specs,
    links: links,
    price: price,
    currency: currency,
    needsZip: lower.indexOf('zip code') >= 0 || lower.indexOf('postal code') >= 0,
    needsLogin: lower.indexOf('sign in to read') >= 0 || lower.indexOf('sign in to continue') >= 0
      || lower.indexOf('log in to read') >= 0 || lower.indexOf('log in to continue') >= 0,
    multiVariant: lower.indexOf('select a size') >= 0 || lower.indexOf('select a color') >= 0,
    priceRange: ranged,
    visitorCheck: visitor,
    wideStats: WIDE ? wideStats : undefined
  });
})()
""".strip()
_JS = _JS_TEMPLATE
# W1's second cycle: the wide extractor and up to 400 distinct links (PROTOCOL-3, 2026-12-13).
_JS_WIDE = _JS_TEMPLATE.replace("var WIDE = false;", "var WIDE = true;", 1)


@dataclass(frozen=True)
class PriceBracket:
    before: str
    after: str
    currency: str
    volatile: bool


def read_script(url: str, window: int, *, wide: bool = False) -> str:
    """Navigate the gold window's tab by page script, read it, and leave it on about:blank.

    wide is W1's second-cycle read: more sections opened, wider rows and links."""
    navigate = f"location.href = {json.dumps(url)}"
    reader = _JS_WIDE if wide else _JS
    opening = (
        f"""
  execute({json.dumps(_OPEN_WIDE)});
  delay(1.5);"""
        if wide
        else ""
    )
    return (
        _PROBE
        + f"""
function run(argv) {{
  const match = goldTab(argv, {window});
  if (match.error) return JSON.stringify(match);
  const {{pid, tab, execute}} = match;
  const url = () => pid ? ObjC.unwrap(tab.valueForKey("URL")) : tab.url();
  const loading = () => pid ? ObjC.unwrap(tab.valueForKey("loading")) : tab.loading();
  if (execute("document.visibilityState") !== "visible") {{
    return JSON.stringify({{error: "{_HIDDEN}"}});
  }}
  function finish(reply) {{
    try {{ execute("location.replace('about:blank')"); }} catch (error) {{}}
    return reply;
  }}
  execute({json.dumps(navigate)});
  for (let spins = 0; spins < 40; spins++) {{
    delay(0.5);
    if (url() !== "about:blank" && !loading()) break;
  }}
  if (url() === "about:blank") return finish(JSON.stringify({{error: "wrong tab"}}));
  for (let i = 0; i < 2; i++) {{
    execute({json.dumps(_SCROLL)});
    delay(1.5);
  }}
  execute({json.dumps(_OPEN_SPECS)});
  delay(1.5);{opening}
  if (execute("document.visibilityState") !== "visible") {{
    return finish(JSON.stringify({{error: "{_HIDDEN}"}}));
  }}
  return finish(execute({json.dumps(reader)}));
}}
"""
    )


# A person opens a shop's pages seconds apart, not back to back. On 2026-12-11 Home Depot
# began serving its error page to capbench-gold after about 40 reads in one evening.
GOLD_PACE_S = 15.0
_LAST_READ: dict[str, float] = {}


# Draws run in parallel processes share the one capbench-gold window: one read at a time.
WINDOW_LOCK = Path(
    os.environ.get("CAPBENCH_GOLD_LOCK", Path.home() / ".hearth-bench" / "capability" / "gold.lock")
)


@contextmanager
def window_lock(path: Path = WINDOW_LOCK) -> Iterator[None]:
    """Hold the gold window across processes until the read ends."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def capture_page(url: str, *, follow: bool = False, wide: bool = False) -> PageView:
    """The draw's capture. Tests call read_page with a stand-in runner instead."""
    require_only_gold(CHROME)
    pace(urlsplit(url).hostname or "")
    with window_lock():
        return read_page(url, osascript, follow=follow, wide=wide)


def pace(
    host: str,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Wait until GOLD_PACE_S has passed since the last gold read of this host."""
    last = _LAST_READ.get(host)
    if last is not None:
        wait = last + GOLD_PACE_S - clock()
        if wait > 0:
            sleep(wait)
    _LAST_READ[host] = clock()


def require_only_gold(chrome: Path) -> None:
    """Stop unless only capbench-gold allows JavaScript from Apple Events.

    Profiles are named by folder, not display name, so the log carries no personal name.
    """
    try:
        state = json.loads((chrome / "Local State").read_bytes())
    except (OSError, ValueError) as exc:
        raise PoolError(f"{_PROFILE}: cannot read Chrome Local State") from exc
    cache = state.get("profile", {}).get("info_cache", {})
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


def read_page(url: str, run: Runner, *, follow: bool = False, wide: bool = False) -> PageView:
    """Read twice at most. A wrong tab rejects the candidate; a window problem stops the draw.

    With follow, the page a redirect lands on is the page: a login wall is usually a redirect.
    """
    reason = "no window"
    for _attempt in range(2):
        window = gold_window(run)
        try:
            return _read_once(url, window, run, follow, wide)
        except Reject as error:
            reason = str(error)
            if reason == _HIDDEN:
                raise PoolError(
                    f"{_PROFILE} window is hidden; start Chrome with"
                    " --disable-backgrounding-occluded-windows (CAPTURE-B3.md) or put the window"
                    " on screen, then resume the same draw"
                ) from error
            if reason in _WINDOW:
                _FOUND.clear()
            if reason not in _RETRY:
                raise
    if reason in _WINDOW:
        gold_window(run)  # A broken window must stop the draw before logging a page rejection.
    raise Reject(reason)


def gold_window(run: Runner) -> int:
    """Keep a proven window id while it answers. Restore or open one only on a miss."""
    if "id" not in _FOUND:
        found = _probe_window(run)
        if found == "minimized":
            _wait_for_owner_idle()
            found = _probe_window(run, restore=True)
        _FOUND["id"] = found if isinstance(found, int) else _open_gold_window(run)
    return _FOUND["id"]


def owner_idle_seconds() -> float:
    """Seconds since the owner last touched the keyboard or mouse; 0 when unreadable."""
    result = subprocess.run(
        ["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d", "4"],
        capture_output=True,
        text=True,
        check=False,
    )
    found = re.search(r'"HIDIdleTime" = (\d+)', result.stdout)
    return int(found.group(1)) / 1e9 if found else 0.0


def _wait_for_owner_idle() -> None:
    if owner_idle_seconds() >= _IDLE_S:
        return
    print(
        f"{_PROFILE}: waiting until the keyboard and mouse are idle for {_IDLE_S:.0f} s",
        file=sys.stderr,
        flush=True,
    )
    while owner_idle_seconds() < _IDLE_S:
        time.sleep(_IDLE_POLL_S)


def _probe_window(
    run: Runner, *, deadline: float | None = None, restore: bool = False
) -> int | str | None:
    """The gold window id, "minimized" for a minimized one left as it is, or None."""
    try:
        script = find_gold(restore=restore)
        raw = osascript(script, deadline=deadline) if run is osascript else run(script)
        data = json.loads(raw)
    except (Reject, json.JSONDecodeError, subprocess.TimeoutExpired):
        return None
    if isinstance(data, dict) and data.get("error") == "minimized":
        return "minimized"
    found = data.get("window") if isinstance(data, dict) else None
    if not isinstance(found, int) or isinstance(found, bool):
        return None
    return found


def _open_gold_window(run: Runner) -> int:
    """Hand the request to the running default Chrome, then wait for the gold probe."""
    try:
        directory = profile_directory(CHROME / "Local State", name=_PROFILE)
    except (OSError, json.JSONDecodeError) as exc:
        raise PoolError(f"{_PROFILE}: cannot read Chrome Local State") from exc
    except ValueError as exc:
        raise PoolError(f"{_PROFILE}: {exc}") from exc
    if _main_pid(include_single=True) is None:
        raise PoolError(f"{_PROFILE}: cannot identify the running default Chrome")
    _wait_for_owner_idle()
    try:
        front = int(run(_FRONTMOST))
    except (Reject, ValueError) as exc:
        raise PoolError(f"{_PROFILE}: could not identify the frontmost application") from exc
    try:
        request = subprocess.Popen(  # noqa: S603 - fixed binary and one profile directory argument
            [_CHROME_BINARY, f"--profile-directory={directory}", "about:blank"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise PoolError(f"{_PROFILE}: could not request a Chrome window: {exc}") from exc
    try:
        deadline = time.monotonic() + _OPEN_TIMEOUT_S
        while time.monotonic() < deadline:
            found = _probe_window(run, deadline=deadline, restore=True)
            if isinstance(found, int):
                return found
            time.sleep(max(0, min(0.5, deadline - time.monotonic())))
        raise PoolError(f"{_PROFILE}: no window answered the probe within {_OPEN_TIMEOUT_S} s")
    finally:
        request.poll()  # Reap the handoff process if it exited. Never wait on or signal Chrome.
        _restore_focus(run, front)


def _restore_focus(run: Runner, pid: int) -> None:
    # Target the original process, even when several apps share a name. Never relaunch it.
    try:
        restored = run(f"""
ObjC.import("AppKit");
function run() {{
  const app = $.NSRunningApplication.runningApplicationWithProcessIdentifier({pid});
  if (app.isNil() || app.active) return true;
  return app.activateWithOptions($.NSApplicationActivateIgnoringOtherApps);
}}
""")
    except Reject as exc:
        raise PoolError(f"{_PROFILE}: could not restore the frontmost application") from exc
    if restored != "true":
        raise PoolError(f"{_PROFILE}: could not restore the frontmost application")


def find_gold(*, restore: bool = False) -> str:
    """Run the probe in each window's active tab; answer the id of the one Chrome lets run it.

    The ids are read first: "window k" is a live position that Chrome reorders, so a
    position read after the probe can name another window (seen 2026-12-11). Other
    profiles refuse the probe without running it, and no tab is opened anywhere.
    """
    probe = _PROBE.replace("const RESTORE = false;", "const RESTORE = true;") if restore else _PROBE
    return (
        probe
        + """
function run(argv) {
  const match = goldTab(argv);
  return JSON.stringify(match.error ? match : {window: match.id});
}
"""
    )


def _read_once(
    url: str, window: int, run: Runner, follow: bool = False, wide: bool = False
) -> PageView:
    raw = run(read_script(url, window, wide=wide))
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
    if not follow and not _same_page(url, seen):
        raise Reject("wrong tab")
    return PageView(
        url=seen if follow and seen else url,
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


def _main_pid(*, include_single: bool = False) -> int | None:
    """Disambiguate instances for JXA and verify the default instance before opening."""
    result = subprocess.run(
        ["/usr/bin/pgrep", "-x", "Google Chrome"], text=True, capture_output=True, check=False
    )
    pids = result.stdout.split()
    if result.returncode or (not include_single and len(pids) < 2):
        return None
    candidates = []
    for pid in map(int, pids):
        try:
            args = psutil.Process(pid).cmdline()
        except (psutil.Error, OSError):
            return None
        if not args:
            return None
        if not any(arg.partition("=")[0] == "--user-data-dir" for arg in args[1:]):
            candidates.append(pid)
    return candidates[0] if len(candidates) == 1 else None


def osascript(script: str, *, deadline: float | None = None) -> str:
    pid = _main_pid()
    args = [] if pid is None else [str(pid)]
    result = subprocess.run(  # noqa: S603 - the only variable argument is a numeric PID
        ["osascript", "-l", "JavaScript", "-", *args],  # noqa: S607 - system JXA runner
        input=script,
        text=True,
        capture_output=True,
        check=False,
        timeout=None if deadline is None else max(0, deadline - time.monotonic()),
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise Reject("bench window did not answer")
    return result.stdout.strip()


def _same_page(asked: str, seen: str) -> bool:
    left, right = urlsplit(asked), urlsplit(seen)
    same_site = _site(left.netloc) == _site(right.netloc)
    return same_site and left.path.rstrip("/") == right.path.rstrip("/")


def _site(netloc: str) -> str:
    return netloc.casefold().removeprefix("www.")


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
