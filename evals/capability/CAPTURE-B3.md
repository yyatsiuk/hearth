# Capturing benchmark 3 gold

The capture reads text out of an ordinary Google Chrome window. It does not launch Chrome, it does not pass an automation flag, and it does not attach the DevTools Protocol. The owner starts Chrome once with one launch option, below. An unpacked extension was the other option. It would be a second program inside the page, closer to automation than a script the person allowed to read the window they already opened. AppleScript is the one used.

The profile is the signed-out profile named capbench-gold, in the owner's existing Google Chrome. The script never passes a user-data directory. Chrome keeps Allow JavaScript from Apple Events per profile, and the draw refuses to start a read unless capbench-gold is the only profile with it on. The script finds the capbench-gold window itself: it runs a one-word script in the active tab of each window, and Chrome refuses that script in every other profile without running it. It keeps that window's id and proves the profile again before every read, so the asked URL opens only in capbench-gold. The window does not have to be in front. The capture never opens a tab or sets a URL through AppleScript, because on 2026-12-11 both made Chrome the frontmost app over the owner's work, while running a page script did not. The page script navigates the gold tab, the script reads it, and the tab returns to about:blank. The owner can keep using the Mac and Chrome during a draw, and the capture needs no macOS Accessibility permission. If the gold window is minimized or missing, the capture restores it, or asks the running Chrome for a blank capbench-gold window, only after the keyboard and mouse have been idle for two minutes, then hands focus back to the app that was in front. It never moves a window while the owner is working, and never asks him to open one (2026-12-12). (Requiring the front window failed on 2026-12-11: Chrome kept a full-screen window as its front window after capbench-gold was clicked.)

## Reading the specifications

Before reading, the capture scrolls to the bottom twice, because shops load specification tables only when scrolled into view (Home Depot showed 0 table rows on load and 21 after scrolling). It then opens at most three collapsed controls whose label names specifications, as a person would to read them: Target keeps its specification rows in an accordion that is empty until opened. Specification rows are read from table rows, definition lists, bold label rows (`<b>Label</b>: value`, Target's form) and plain `Label: value` list items under a heading that names specifications (Academy's form, 2026-12-12).

## Covered and locked windows

Chrome normally tells a page in a covered window that it is hidden, and some shops answer a hidden page differently. On 2026-12-11 Home Depot served its error page to the covered capbench-gold tab, and the real product page, price included, once the window was on screen. A locked screen covers every window the same way. So Chrome is started with `--disable-backgrounding-occluded-windows`, which keeps a covered window counted as visible. It is not an automation flag: it sets no webdriver property and opens no debugging port. Checked on 2026-12-11: in a throwaway profile covered by another window, the page reported visible and kept drawing frames with the option, and reported hidden and drew none without it. With the option, the covered capbench-gold window read the same Home Depot product page with its price and specification rows.

To start Chrome that way, quit it, then run:

```bash
open -a "Google Chrome" --args --disable-backgrounding-occluded-windows --restore-last-session
```

If Chrome shows its profile picker, open each profile again from the picker (or with `--profile-directory`); the last session comes back. The capture checks visibility before and after loading. A hidden gold page, for example after Chrome was restarted without the option, stops the draw with an error instead of logging a rejection.

## The one click

Chrome is already open on the capbench-gold profile, signed out.

In that window: View, Developer, Allow JavaScript from Apple Events.

That checkbox is the click. It lasts until Chrome quits, so leave Chrome open for the draw. If a site shows a visitor check, pass it yourself or let the task be rejected. The script does not click, type, or solve a check.

## What the draw does

`capture_page` in `evals/capability/capture_bench.py` opens the URL itself, runs a short script, and turns the reply into the page view the shop and refusing-page rows already use. A wrong tab or a failed read is tried once more and then rejects the candidate. A visible check rejects the candidate and is recorded as a visitor check. The price is the JSON-LD or microdata offer. A page with no structured price keeps its specification and marks the price sub-score unavailable.

## Price bracket

For a shop price, capture once just before the first arm and once just after the last. `bracket` flags the task volatile when the two prices differ. Either decimal value and its currency is accepted. The task is kept.
