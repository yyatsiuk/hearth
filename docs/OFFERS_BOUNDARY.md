# Where the priced-offer kinds touch the core

A map for the round that puts the offer kinds behind an optional boundary. Facts only;
each line names its file and line in the commit that adds this file (its base is `main` at
`7d3dd7aa`). `fix/plumbing-r1` edits `engine/router.py` and `daemon/tool_handlers.py`, so
lines there move once it merges.

**The offer kinds** are `cars/` (141 files, 24,545 lines), `homes/` (28, 3,490), `jobs/`
(32, 3,634), `products/` (29, 3,768), `availability/` (30, 4,764), `offers.py` (195) and
`daemon/offer_*.py` (13 files, 1,889). Everything else under `src/hearth` is "the core".
Paths below are under `src/hearth` unless they start with `tests/` or `evals/`.

**Method.** An AST scan of every `import` and `from ... import` in `src/hearth` and `tests`,
module level and inside functions, plus `rg` for references that are not imports (names in
strings, settings, reply text). Counts are imported names, not statements.

## 1. The core imports or calls an offer kind

| File:line | What | For what |
|---|---|---|
| `cli.py:17` | `availability_types` (`KIND_HELP`, `CarClass`, `Kind`, `Order`) | Travel command arguments; a core-located module only offer code uses (section 3) |
| `cli.py:20-21` | `cars.contracts` (`Kind`, `ListingSort`, `Market`, `SaleState`) | Car command arguments |
| `cli.py:29` | `cli_cars.with_selector_help` | Each car kind's `--help`; section 3 |
| `cli.py:44-45` | `offers` (`CAR_TOPICS`, `FAMILY_KINDS`, `PUBLIC_KINDS`, `DESCRIPTION`) | The `hearth offers` group |
| `cli.py:60, 69` | `offers_app`, added as `offers` | The group itself |
| `cli.py:261-490` | Hidden `availability` (264), `cars` (307), `homes` (350), `home_check` (375), `product` (399), `job` (428); ``_offer_command` (455); help texts (462-475) and registration loops (477-490) | Every kind's command; each sends the `offers` reply (288, 347, 372, 396, 425, 452) |
| `daemon/tool_handlers.py:11-13` | `availability_types`, `cars.contracts` | Argument types of the two hidden handlers below |
| `daemon/tool_handlers.py:109-146` | `@tool availability`; in the function `availability` (132), `availability.arguments` (138) | Travel lookups; its schema is part of the `offers` listing |
| `daemon/tool_handlers.py:148-210` | `@tool cars`; in the function `cars.reader`, `cars.registry`, `cars.render`, `cars.service` (172-175), `daemon.offer_history`, `offer_model`, `offer_reads` (184-186) | Car lookups; its schema is part of the `offers` listing |
| `daemon/tool_registry.py:50, 55-56, 64` | `offers.FAMILY_KINDS`, `offer_tool` in `catalog()` | Builds the `offers` definition from the two hidden handlers' schemas; keeps `availability` and `cars` out of every listing |
| `daemon/tool_registry.py:73-108` | `offers.CAR_TOPICS`, `offer_arguments`, `offer_family` in `run()`; `offer_homes` (92), `offer_products` (96), `offer_jobs` (100), `offer_cars` (104) | Tool-set check of an offers call (75-87) and dispatch by family (88-108) |
| `daemon/replies.py:19, 40-53` | `offers.offer_family`; in the function `cars.reader.argument_error` (42), `availability.arguments.argument_error` (51) | Each family's own argument-error reply |
| `daemon/replies.py:27-28` | `"cars"`, `"offers"` in `_DISCONNECT_SENSITIVE` | Stop the work when the caller disconnects |
| `daemon/app.py:57-58` | `"availability"`, `"offers"` mapped to `scrape` | Usage statistics category |
| `daemon/app.py:222-224` | A fresh public `/v1/scrape` read without fallback returns before the session notice is taken | Travel reads leave the session's notice for a later reply |
| `daemon/client.py:140` | Endpoints ending in `/offers` or `/cars` | A 370 s read timeout for a problem-series call |
| `engine/router.py:19-20` | `availability.ready.wait_for_results`, `availability.responses.OfferResponses` | Engine hooks for travel pages |
| `engine/router.py:1031-1041` | `OfferResponses.observe(reader.session, url)`, then `offers.enrich(...)` | On KAYAK car and flight pages and the Eurostar search, adds the site's own completed API responses to the document |
| `engine/router.py:1130-1131` | `wait_for_results(...)` before the snapshot | Waits for KAYAK's and Eurostar's result list on a public read |
| `engine/router.py:1173` | `public_travel=public` | Passes the travel flag to `from_snapshot` |
| `engine/documents.py:6, 107, 201-202` | `availability.public_page.with_public_travel` | Rewrites a public travel page's document from its snapshot |
| `engine/job_board_line.py:46-50` | Reply text only | A scrape of a Greenhouse, Lever or SmartRecruiters board front page names the `offers` tool (kind `job`). Under `core`, `small` and `research` that tool is not listed; the line also gives the `hearth offers job` command |
| `config.py:293, 510` | `ConnectedOffersSearchSettings`, field `connected_offers_search` | Shops whose search a product call may run as the owner |
| `connected_browser/service.py:306-312` | `after == "offers"` | Signed-in fallback for a product call's store search |
| `tool_sets.py:17-19` | No import | `offers` is listed only in `all` |

## 2. Offer kinds reach back into the core

Imports, by core module (all 32 core modules the offer kinds import):

| Core module | Names imported | First sites |
|---|---:|---|
| `models` | 119 | `availability/__init__.py:27`, `availability/calendar.py:17`, `availability/compare.py:10` |
| `engine/snapshot` | 59 | `availability/airports.py:12`, `availability/calendar.py:20`, `availability/car_route.py:13` |
| `request_context` | 16 | `cars/history/recalls.py:23`, `cars/history/web.py:29`, `cars/reader.py:35` |
| `document_output` | 12 | `availability/flight_results.py:13`, `availability/result.py:10`, `cars/analysis/presentation.py:11` |
| `ports` | 12 | `cars/cost/reader.py:12`, `cars/history/recalls.py:22`, `cars/history/web.py:28` |
| `daemon/reply_protocol` | 11 | `daemon/offer_cars.py:30`, `daemon/offer_depreciation.py:30`, `daemon/offer_home_check.py:12` |
| `engine/structured_data` | 9 | `cars/marketplaces/structured.py:20`, `homes/detail.py:17`, `homes/pages.py:14` |
| `availability_types` | 8 | `availability/__init__.py:25`, `availability/cars.py:16`, `availability/query.py:16` |
| `config` | 6 | `cars/history/addresses.py:13`, `cars/inventory_hints.py:13`, `cars/problems/investigations.py:21` |
| `daemon/tool_support` | 6 | `daemon/offer_cars.py:31`, `daemon/offer_history.py:11`, `daemon/offer_homes.py:13` |
| `daemon/schemas` | 4 | `availability/__init__.py:26`, `availability/direct_hotel.py:20`, `availability/query.py:17` |
| `data_tree` | 4 | `cars/cost/economy.py:17`, `cars/official/economy.py:22` |
| `engine/router` (`ScrapeResult`) | 4 | `cars/reader.py:31`, `homes/reader.py:14`, `jobs/reader.py:26`, `products/reader.py:11` |
| `engine/urls` | 4 | `cars/reader.py:32`, `homes/reader.py:16`, `jobs/reader.py:28`, `products/reader.py:13` |
| `connected_browser/catalog` | 3 | `products/owner.py:26` |
| `engine/adapters/official_urls` | 3 | `cars/official/nhtsa.py:29-30`, `cars/service.py:38` |
| `connected_browser/status` | 2 | `products/owner.py:28` |
| `engine/checks` | 2 | `cars/history/recalls.py:19`, `products/owner.py:29` |
| `engine/detect` | 2 | `cars/guides/_provider.py:10`, `cars/marketplaces/coverage.py:7` |
| `policy` | 2 | `cars/contracts.py:27`, `daemon/offer_refusals.py:14` |
| `connected_browser/after_check`, `connected_browser/fallback` | 1 each | `cars/history/recalls.py:17-18` |
| `connected_browser/quota`, `connected_browser/service` | 1 each | `products/owner.py:25, 27` |
| `engine` (`Engine`) | 1 | `cars/reader.py:30` |
| `engine/adapters/official_data` | 1 | `cars/official/nhtsa.py:28` |
| `engine/markdown` | 1 | `cars/render_text.py:6` |
| `engine/own_place`, `engine/own_place_words` | 1 each | `products/reader.py:10`, `products/rows.py:8` |
| `engine/page_completeness` | 1 | `cars/history/recalls.py:20` |
| `text_cut` | 1 | `cars/render_recalls.py:8` |
| `tool_schema` | 1 | `offers.py:7` |

At run time the offer handlers take the daemon's services from the call context
(`daemon/tool_support.py:28-31`, `current` at 92): the engine at `daemon/offer_cars.py:138-139`,
`offer_history.py:16`, `offer_homes.py:111`, `offer_jobs.py:127`; the search client at
`offer_history.py:19`; the service at `offer_products.py:132`; the policy gate at
`offer_refusals.py:94`. The readers read pages through the `ports.ScrapeEngine` protocol and
`engine.router.ScrapeResult` (`cars/reader.py:30-34`, `homes/reader.py:14-18`,
`jobs/reader.py:26-31`, `products/reader.py:11-15`).

Inside the boundary the kinds share code through `cars/`: 23 files of `homes/`, 10 of
`jobs/` and 12 of `products/` import `hearth.cars` or `daemon.offer_reads` (for example
`homes/rows.py:8`, `jobs/contracts.py:9`, `products/category.py:15`); `availability/` imports
none.

## 3. What exists only for the offer kinds outside their packages

- **No module under `engine/` is imported only by offer code.** Every engine module the kinds
  import (table above) is also imported by the core.
- **Offer-only code inside `engine/`:** `router.py:19-20, 1031-1041, 1130-1131, 1173` and
  `documents.py:6, 107, 201-202` (section 1). These hooks act on `www.kayak.com` `/cars/`
  and `/flights/` pages and on the Eurostar search (`availability/responses.py:35-50`,
  `availability/ready.py:18-29`).
- **Core-located modules only offer code uses:** `availability_types.py` (imported by
  `cli.py:17`, `daemon/tool_handlers.py:11`, `offers.py:5` and 8 names in `availability/`)
  and `cli_cars.py` (imported only by `cli.py:29`).
- **Core code that names the kinds without importing them:** `daemon/replies.py:27-28`,
  `daemon/app.py:57-58, 222-224`, `daemon/client.py:140`, `config.py:293, 510`,
  `connected_browser/service.py:306-312`, `engine/job_board_line.py:46-50`.

## 4. Tests and evals that would move

- Whole directories: `tests/unit/cars/` (61 files), `tests/unit/homes/` (10),
  `tests/unit/jobs/` (11), `tests/unit/products/` (8); every Python file in each imports an
  offer kind, and none holds a non-Python fixture.
- `tests/unit/test_availability*.py` (12 files), `tests/browser/test_availability_ready.py`,
  `tests/browser/test_cars_read.py`.
- `tests/unit/engine/test_own_place.py` (imports `products.join`, `query`, `reader`,
  `render`, `shops` at 12-16): an engine test that runs through the product kind.
- Two tests in `tests/unit/test_tool_sets.py`: the `offers` schema budget (102) and the
  offers aliases under each lean set (134).
- Evals: `evals/cars/*.py` (13 files), `evals/products/run.py`, and
  `evals/tools/tool_call_checks.py`, which imports `availability.query`,
  `daemon.offer_car_plan`, `offer_home_check`, `offer_homes`, `offer_jobs`,
  `offer_products` and `offers` (14-24) to check the offers prompts of
  `evals/tool-calls/prompts.yaml` (15 of its 34 prompts).

That is 105 test files by import, plus the two tests and the eval files above.

## 5. The seam

Every core-to-offer edge in section 1 is one of five kinds: a tool definition (the
`offers` entry and its two hidden handlers), a call dispatch with its argument-error reply,
a CLI command group, three engine page hooks (`observe`/`enrich`, `wait_for_results`,
`with_public_travel`), and a settings table.

Smallest seam (recommendation): one core registry that the offers package fills when it is
importable, holding (1) MCP tools with their dispatch and argument-error reply, (2) Typer
groups, (3) page hooks before the snapshot, on the CDP session and after the document.
`tool_registry.load_tools`, `cli.py` and `engine/router.py` read the registry instead of
importing offer modules; without the package, `all` would list fourteen tools.
