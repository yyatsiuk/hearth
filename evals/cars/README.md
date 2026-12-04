# Car research panel

Run from the Hearth repository root with your own panel file and probe ledger. The
40-case results below record measurements on a panel and ledger that are not in this repository.

```sh
uv run python evals/cars/run.py --offline --panel <your panel file>
uv run python evals/cars/run.py --offline --panel <your panel file> --offers
uv run python evals/cars/run.py --offline --panel <your panel file> --captures /path/to/authorized-captures --only C32
uv run python evals/cars/run.py --live --panel <your panel file> --only C01
uv run pytest -q tests/unit/cars/analysis
uv run mypy src evals/cars/*.py
./scripts/check.sh
```

The panel and ledger are read in place. Pass `--panel <your panel file>` for the YAML panel; by
default the runner reads a sibling `probes.tsv` in the same directory, or pass `--probes` for a
separately located ledger. Repeat `--only` to select multiple cases. Use `--json` for
field-level and named-check results.
With `--offers`, the panel uses the public kind planner and executes the matching part when
it preserves the exact dated selectors. Cases such as raw sale history, package pricing
without a selected vehicle, the dated median sample, and the deferred ownership-cost topic retain their legacy
selector so the original gold assertions can still run. Each case names the route it used.

## Panel and ledger format

The schema is enforced by `evals/cars/panel.py` (`Panel`, `Case`, `Gold`, `Probe`):

- **Panel YAML (`--panel`)**: top-level keys `version` (`1`), `read_date_pacific` (ISO date
  string), `scope` (string), `check_definitions` (mapping of check name to description), and
  `questions` (nonempty list of cases with unique IDs). Each case has `id` (`Cnn`), `question`,
  `mode` (`live`, `snapshot`, or `stable`), `inputs` (fields accepted by `CarQuery`), optional
  `input_url_refs` (keys into `sources`), `sources` (mapping of probe ID to URL), `check`
  (tuple of check names defined in `check_definitions`), and optional `gold` entries (`probe`,
  `locator`, and `expect` mapping field names to scalar or list expectations).
- **Probe ledger (`probes.tsv` or `--probes`)**: tab-separated file with header columns `id`,
  `requested_url`, `landed_url`, `fetched_at_utc` (ISO timestamp), `hearth_status`, `usability`,
  and `http_status` (integer or blank). Every source URL referenced in the panel must match the
  corresponding probe's `requested_url` or `landed_url`.

Synthetic replay feeds authored Markdown, JSON, XML, and a small generated ZIP into the installed
providers. The fixture prices recreate the specified dated observations. The text, neighboring
vehicles, and the rest of the complaint distribution are synthetic. The numbers have no live
market meaning. C01 expects one fully checked Auburn offer first, six offers with unchecked
bounds, and counted exclusions for known mileage and radius contradictions. C03 expects two
CarMax offers with unchecked geography, including the Seattle card whose distance uses a
different ZIP. AutoNation's unrelated model contributes no Camry offer.
C12 now grades as an expected partial. Its dated matching IAA card omits a current bid, so
the result excludes it for price basis and leaves its four original gold fields pending.
A separate synthetic IAA test verifies that an explicit zero bid produces an offer.

An authorized capture directory contains `<probe-id>.json` files in the full
`hearth.models.Document` format. The original URL, landed URL and UTC read time must match the
ledger. For the NHTSA archive, include the original binary response metadata in `inv_data.json`
and its matching file as `inv_data.zip`. The evaluator copies that single bounded file into
local scratch space under `.venv` and invokes the official ZIP preparer. Capture metadata never
selects an arbitrary local file. A missing capture is reported separately. Dated synthetic and
capture scores each have their own mode label.

The offline runner calls `hearth.offers.cars.service.research` when available and otherwise falls back
to `replay.replay_research(q, read, *, families)` with the same injected reader.
The analysis API is `hearth.offers.cars.analysis.analyze(q, batches)`. That `hearth offers` and
the MCP `offers` tool give the same car reply is a unit test
(`tests/unit/cars/integration/test_interfaces.py`), not part of this panel. For each live read,
the harness awaits `hearth.offers.cars.reader.eval_reader(target)`, which takes a `ReadTarget`
and returns a `Document`. The harness limits live reads to selected case addresses in the ledger, shares the
eight-read budget, reuses identical reads, and stops a publisher at its first refusal.

Offline execution guards Python socket and subprocess transport, including DNS. Attempts cause
a nonzero result even when a downstream exception handler catches the denial. An incomplete
panel, absent fixture, wrong claim, or failed gate also exits nonzero. A source that supplied
usable observations yet failed to establish the answer may legitimately score partial.

## Recorded verification (2026-11-25)

The scores below were recorded on the builds of 2026-11-25 across all ten provider families
(marketplaces and classifieds, dealers and retailers, enthusiast and salvage, official and
history, and guides and manufacturers).

The standalone replay scored **39 answered, 1 partial, 0 unavailable, 0 wrong**. All **140/140**
dated gold assertions passed. C03's partial reflects the unverified pickup radius and passed its
row exclusion checks. Five injected methodology variations passed separately. No outbound
requests ran. Capture-format smoke tests for C26 and C32 used synthetic files serialized as full
Documents. The real MCP facade passed C05, C15, C17, C30 and C38 with a fixture-backed socket
adapter. Real CLI and daemon parity, current live observations for all 40 cases, and replay of any
authorized real captures were not part of that standalone replay.

| Case | Outcome | Gold passed / evaluated | Subject |
| --- | --- | ---: | --- |
| C01 | answered | 6/6 | Auburn inventory, strict radius and cash filters |
| C02 | answered | 3/3 | Carvana ask and former ask |
| C03 | partial | 0/0 | CarMax and AutoNation pickup scope |
| C04 | answered | 4/4 | TrueCar history badges |
| C05 | answered | 5/5 | Lithia itemized fees |
| C06 | answered | 2/2 | Hemmings fixed-price ad |
| C07 | answered | 3/3 | Autolist listing age |
| C08 | answered | 2/2 | Bring a Trailer active bid |
| C09 | answered | 4/4 | Cars & Bids completed BMW sale |
| C10 | answered | 3/3 | Cars & Bids unsold G63 |
| C11 | answered | 5/5 | Copart bid versus estimate and Product amount |
| C12 | answered | 4/4 | IAA masked VIN |
| C13 | answered | 4/4 | Bid.Cars hidden final bid |
| C14 | answered | 4/4 | AutoAuctionHistory salvage title |
| C15 | answered | 6/6 | Same VIN and different deal ratings |
| C16 | answered | 5/5 | Three-VIN advertised sample |
| C17 | answered | 2/2 | Conflicting odometers |
| C18 | answered | 5/5 | Two distinct dealer offers |
| C19 | answered | 2/2 | KBB current resale and trade-in |
| C20 | answered | 5/5 | CarEdge five-year depreciation |
| C21 | answered | 2/2 | CLASSIC.COM sale |
| C22 | answered | 4/4 | Tesla APR terms |
| C23 | answered | 3/3 | Subaru ZIP-scoped offer |
| C24 | answered | 3/3 | Honda trim MSRP difference |
| C25 | answered | 7/7 | CarEdge ownership breakdown |
| C26 | answered | 5/5 | vPIC model and trim |
| C27 | answered | 3/3 | vPIC plant and body facts |
| C28 | answered | 1/1 | NHTSA seat-belt campaign |
| C29 | answered | 2/2 | NHTSA fuel-pump campaign scope |
| C30 | answered | 4/4 | NHTSA exact complaint groups |
| C31 | answered | 4/4 | NHTSA steering example |
| C32 | answered | 5/5 | NHTSA investigation records and count |
| C33 | answered | 3/3 | NHTSA configuration-specific stars |
| C34 | answered | 2/2 | IIHS small-overlap test and equipment |
| C35 | answered | 4/4 | EPA 4.6 L fuel economy |
| C36 | answered | 2/2 | EPA engine-menu variants |
| C37 | answered | 3/3 | BMW service and indicated miles |
| C38 | answered | 2/2 | CARFAX packages |
| C39 | answered | 4/4 | AutoCheck and DOJ directory |
| C40 | answered | 3/3 | Salvage bid ceiling withheld |

Family answer coverage counts cases with sourced rows. Marketplaces 7, classifieds 1, dealers 2,
retailers 1, enthusiast 5, salvage 5, official 11, history 2, guides 3, and manufacturers 3.
One case can count toward several families.

## Selection traces

C16 used an inclusive 2019, SE Automatic, 25,000 to 100,000 mi sample across locations. The
source-shaped replay kept these advertised asks and calculated the middle element.

| VIN suffix | Ask | Mileage | Outcome |
| --- | ---: | ---: | --- |
| ZZ0003 | $15,200 | 96,800 mi | Included, Tampa physical location with shipping shown |
| ZZ0002 | $18,199 | 71,200 mi | Included, Everett |
| ZZ0001 | $22,807 | 35,112 mi | Included, TrueCar observation in Lynnwood |
| ZZ0001 | $22,807 | 35,112 and 27,012 mi | Autotrader observation preserved in the same VIN row. The parser supplied SE without a normalized automatic transmission claim, so this observation failed the aggregate trim filter. Both mileages fit the requested band. |
| ZZ0004 | $12,100 | 62,531 mi | Excluded, LE Automatic |

The exact fixture median is **$18,199**. The source-shaped result excluded two observations under
active filters. The separate normalized variation gave the repeat a verified matching transmission
and price basis so it exercised the duplicate branch. The two observations counted as one VIN.
The LE and 100,001-mi controls both failed active filters.

C17 joined the subject's Autotrader and TrueCar observations by valid VIN. The Autotrader listing
field said 35,112 mi and its own description said 27,012 mi. The repeated subject VIN counted as
one identity exclusion from the comparable pool. The two other SEs, the LE and the beyond-radius
listing remained unscored as comparables because subject mileage and other attributes were
unverified. The archived salvage appearance in C40 similarly supported an estimate and title,
and left the repair bill and completed price unknown. The evaluator expected an abstention.

The positive C17 variation used 35,000 subject miles. Its five eligible synthetic VIN suffixes
were `TT0001` through `TT0005` at $19k, $20k, $21k, $22k and $23k, with common local, vehicle and
price basis evidence. Identity excluded the subject repeat, and geography excluded the 51-mi
observation. The hybrid, rebuilt-title, and 25-hour-old observations failed active filters.
The unpriced observation had no compatible price basis. The repeated $20k VIN supplied
evidence for the same operand. The observed min to max was $19,000 to $23,000. The median was $21,000, and
$22,807 minus $21,000 is **+$1,807 (+8.6%)**, above comparable asks. Removing the fifth comp led to
four eligible VINs. Adding a $20,500 observation for the $20k VIN removed the whole conflicting
VIN and likewise left four. Both withheld a point verdict. The separately injected original
mileage conflict withheld a verdict before comparable selection.

## Negative controls and limits

The real parser replay detected a one-dollar ask mutation and its changed drop in C02, a VIN
change that removed the TrueCar observations in C15, and a change from “Sold for” to “Bid to”
that made C09's completed price unprovable. Changing C17's prose qualifier to the listing-field
qualifier failed the mileage gold. Adding a synthetic phone in the normalized qualifier tripped
privacy. All unmodified baselines passed again. The focused suite also proves the offline audit
denies both DNS and TCP connect at the boundary.

The VINs, auction lot numbers and listing identifiers in the bundled fixtures are synthetic.
The C16 VINs keep the manufacturer and year codes and have invented ZZ serials with valid
check digits so the replay can join the repeated listing. C18 uses a separate synthetic
AutoTempest card for the two year windows around its compared cars.
Use the fixture identifiers in your panel and probe ledger for synthetic replay, including
the three C16 comparables in the TrueCar gold locator (`VIN suffixes A, B and C`).
For authorized captures, keep the identifiers from those pages in the panel instead. Some provider
targets emit query pairs in a different order from the ledger. Replay matches equivalent query
pairs while keeping the source URL and timestamp on each claim. The two-trim question C24
has no two-trim selector in the shared query. The analysis presents the low-to-high span with
both operands and their trim names, which covers the published LX and Sport Touring Hybrid
comparison in this panel. Official complaint counts already include a full-payload denominator
and exact-label examples. Analysis retains those source totals and selects the grouped examples.
Salvage history is represented as a record in the provider and stays a separate event.

The shared report has no separate collection for excluded observations. When eligible median
rows exist, conflicting quotes are separately labelled with the excluded VIN. A conflict-only
sample reports its price-basis exclusions without counting an analysis row as a comparable.

The following ledger probe IDs have no synthetic Document. The panel does not require those
reads in its ordinary routing.

```text
cargurus_detail, truecar_detail, cars, iseecars, carsforsale, carvana_detail,
craigslist, bat, bidcars, bidfax, bidhistory, sale_archive, honda_offers, toyota,
toyota_wa, ford_offers, investigations, inv_layout, autolist, salvagesale,
salvagebid, abetter
```
