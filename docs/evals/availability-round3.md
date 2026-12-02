# Travel lookup measurements, round 3

The original twelve questions went from 6/12 to 9/12 answered in one or two agent calls on the finished snapshots. A second live run of the Seattle week returned only the Alaska calendar, making the repeat result 8/12. In the separate fixed panel of 21 new trips, the reader answered 12 before the changes and 17 after. A flight comparison counts as answered when the two sources each supply a dated fare. A hotel comparison requires a numerical difference between comparable rates.

Across 39 dated replay inputs, displayed offer rows rose from 86 to 161. These inputs include the original tasks, the new panel, and comparison and fallback cases. All 181 offer-to-card checks passed, including both sources wherever a row claimed agreement. All 101 daily prices and 23 additional comparison amounts or calendar minima passed their checks. The historical replay retained all 109 offer rows.

| Source | Finished / live fare searches | First–last start, UTC | Seconds per lookup |
|---|---:|---|---|
| KAYAK | 8/9 | 00:39:12–02:44:51 | 16.33, 36.12, 30.47, 66.57, 33.07, 12.76, 15.76, 13.84, 14.05 |
| Google Flights | 7/7 | 00:39:04–02:45:05 | 7.31, 4.28, 4.04, 11.57, 6.18, 5.04, 5.78 |

A source counted as finished when its public page had confirmed result cards and had finished loading. The four-per-site rolling-hour limit ruled out ten live lookups per source in ten minutes. The ten-minute burst was measured separately using recorded live pages. On SFO–NYC, KAYAK spent 66.57 seconds and left provisional results. Google’s 6.18-second read yielded 27 confirmed nonstop fares, and the default lookup returned five at $170. KAYAK’s live flexible-calendar probe is counted separately from its flight searches. Nine duplicate KAYAK attempts were skipped after the unfinished first response. The first fresh primary attempt after ten minutes succeeded.

## Fare calendars

- SFO–SEA week, finished public grid. Alaska 7/7 dates + KAYAK 7/7 dates · 2027-01-11 to 2027-01-17 · 1 adult, USD one way · lowest 71 on 2027-01-13, 2027-01-16.
- Same arguments on the next live CLI read. Alaska 7/7 dates · 2027-01-11 to 2027-01-17 · 1 adult, USD one way · lowest 89 on 2027-01-11, 2027-01-12, 2027-01-13, 2027-01-14. KAYAK remained 25% complete at the deadline. One of two live flexible searches finished.
- DUB–STN month. Ryanair 31/31 dates · 2027-03-01 to 2027-03-31 · 1 adult, USD one way · lowest 20.83 on 2027-03-09.

## Reply cost

| Output on the same arguments | Before tokens¹ | After tokens¹ | Before / after characters |
|---|---:|---:|---:|
| MCP tool definition | 388 | 388 | 1449 / 1448 |
| SFO–JFK nonstop | 315 | 338 | 829 / 873 |
| SFO–JFK compare | 469 | 492 | 1241 / 1382 |
| SFO–LHR return compare | 576 | 952 | 1439 / 2343 |
| SFO–SEA week, finished public grid | 128 | 238 | 299 / 539 |
| SFO–SEA week, unfinished public grid | 128 | 231 | 299 / 539 |
| DUB–STN month | 67 | 376 | 188 / 760 |
| LAX–JFK compare | 511 | 566 | 1294 / 1490 |
| Lisbon hotels | 607 | 636 | 1657 / 1792 |
| Tahoe rentals | 643 | 644 | 1796 / 1795 |
| LAX SUV | 200 | 205 | 578 / 590 |
| Eurostar | 293 | 297 | 717 / 720 |
| Zephyr compare | 75 | 359 | 301 / 1165 |

¹ Counts use offline o200k_base on compact Unicode tool JSON and the saved replies, substituting the same 32-character delimiter nonce on both sides. Character counts are exact. The Dublin month goes from an empty result to 31 day prices. Direct hotel comparison previously returned a validation error. The return comparison now includes Google’s outbound-only round-trip quotes. A comparison can show up to the requested limit from each source.

## Evidence limits

KAYAK supplies a public multi-airline grid for seven-day requests. Other intervals use the two supported carrier calendars. Google’s outbound selection does not identify a return flight. Booking.com supplied no comparable price for the January Zephyr dates. The direct quote excluded taxes. The public United policy control returned a loading shell. No reservation or paid recovery was used.
