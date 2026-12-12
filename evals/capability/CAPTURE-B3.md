# Capturing benchmark 3 gold

The capture reads text out of an ordinary Google Chrome window. It does not launch Chrome, it does not pass an automation flag, and it does not attach the DevTools Protocol. An unpacked extension was the other option. It would be a second program inside the page, closer to automation than a script the person allowed to read the window they already opened. AppleScript is the one used.

The profile is the signed-out profile named capbench-gold, in the owner's existing Google Chrome. The script never passes a user-data directory. Chrome keeps Allow JavaScript from Apple Events per profile, and the draw refuses to start a read unless capbench-gold is the only profile with it on. The script finds the capbench-gold window itself: it opens a blank tab in each window and runs a one-word script there, and Chrome refuses that script in every other profile. It keeps that window's id and proves the profile again in a blank tab before every read, so the asked URL opens only in capbench-gold. The window does not have to be in front, the owner can keep using the Mac, and the capture needs no macOS Accessibility permission. (Requiring the front window failed on 2026-12-11: Chrome kept a full-screen window as its front window after capbench-gold was clicked.) Checked on 2026-12-11 with the setting on only in capbench-gold: of five open windows, one ran the script and four answered error 12, "Executing JavaScript through AppleScript is turned off". The script then opens the asked URL in that tab, reads it, and closes the tab.

## The one click

Chrome is already open on the capbench-gold profile, signed out.

In that window: View, Developer, Allow JavaScript from Apple Events.

That checkbox is the click. It lasts until Chrome quits, so leave Chrome open for the draw. If a site shows a visitor check, pass it yourself or let the task be rejected. The script does not click, type, or solve a check.

## What the draw does

`capture_page` in `evals/capability/capture_bench.py` opens the URL itself, runs a short script, and turns the reply into the page view the shop and refusing-page rows already use. A wrong tab or a failed read is tried once more and then rejects the candidate. A visible check rejects the candidate and is recorded as a visitor check. The price is the JSON-LD or microdata offer. A page with no structured price keeps its specification and marks the price sub-score unavailable.

## Price bracket

For a shop price, capture once just before the first arm and once just after the last. `bracket` flags the task volatile when the two prices differ. Either decimal value and its currency is accepted. The task is kept.
