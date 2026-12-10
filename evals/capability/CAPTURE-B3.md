# Capturing benchmark 3 gold

The capture reads text out of an ordinary Google Chrome window. It does not launch Chrome, it does not pass an automation flag, and it does not attach the DevTools Protocol. An unpacked extension was the other option. It would be a second program inside the page, closer to automation than a script the person allowed to read the window they already opened. AppleScript is the one used.

The profile is the signed-out profile named capbench, in the owner's existing Google Chrome. The script never passes a user-data directory. It reads whichever window is in front, so that window has to be the capbench window.

## The one click

Chrome is already open on the capbench profile, signed out.

In that window: View, Developer, Allow JavaScript from Apple Events.

That checkbox is the click. It lasts until Chrome quits, so leave Chrome open for the draw. If a site shows a visitor check, pass it yourself or let the task be rejected. The script does not click, type, or solve a check.

## What the draw does

`capture_page` in `evals/capability/capture_bench.py` sends the front tab a short script and turns the reply into the page view the shop and refusing-page rows already use. The script refuses to read a tab whose address is not the page it was asked for.

## Price bracket

For a shop price, capture once just before the first arm and once just after the last. `bracket` flags the task volatile when the two prices differ. Either decimal value and its currency is accepted. The task is kept.
