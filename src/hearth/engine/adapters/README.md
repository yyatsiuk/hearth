# Public adapters

The router tries these public APIs before rendering the original URL. When an endpoint
is unavailable, malformed, rate-limited or blocked, the router reads the page through the
direct and browser tiers. An `ok` page keeps its own diagnostics. If neither source
supplies the page, the adapter failure carries `site_api_unavailable`. A lookup of an explicit
API path also reports the outage when only page prose is available. A 404 or 410
from the endpoint is final (`not_found`). URLs the adapter cannot represent faithfully
continue to the browser. Adapter inputs are
retained as `AdapterCapture` values for offline parser evaluation.

For batch and crawl reads, optional package and filing lookups pause their active timeout
while waiting for host admission. The arXiv and EPO readers also pause it while waiting
for their shared connection or the required interval between requests. Transfers and
parsing consume active time.

Every adapter request passes through `FetchContext.fetch`, which consults the engine's
`EndpointCooldown` (`cooldown.py`) keyed by endpoint host. HTTP 429, a 403 with
`x-ratelimit-remaining: 0` or `retry-after`, a Stack Exchange 400 naming
`throttle_violation`, an adapter's "quota exhausted" error, or three consecutive timeouts
start a cool-down for as long as the server asks (capped at one hour; ten minutes when it
does not say). Until it ends, requests to that host fail immediately with the remembered
failure, so pages go straight to the direct and browser tiers instead of spending the
deadline on an exhausted API (measured 2026-11-17: 56 Stack Overflow pages timed out in
15 minutes once the anonymous quota was gone). 404 and 410 never start one; other hosts,
such as `raw.githubusercontent.com` while `api.github.com` cools, are unaffected. While a
quota or rate limit holds, a GitHub issue page whose HTML holds the whole thread is read over
plain HTTP (`plain_pages.py`).
The Reddit token request goes straight to the token endpoint and is not covered.

- PubChem record pages (`/compound/<CID or name>`, `/substance/`, `/gene/`, `/protein/`,
  `/bioassay/`): the PUG View record as headed sections with values, units and sources; a name
  is first turned into its CID by PUG REST. Pictures are left out, depositor synonym lists stop
  at 40, and a table whose rows the record does not hold is said to be on the page.
  Five requests a second at most. [PUG View](https://pubchem.ncbi.nlm.nih.gov/docs/pug-view).
- NCBI `/gene/<id>`, `/clinvar/variation/<id>`, `/snp/rs<id>`, `/nuccore/<accession>` and
  `/protein/<accession>`: E-utilities document summaries, or the GenBank and GenPept flat file
  for a sequence record. An address with a query, a search or another database is read in the
  browser. Three requests a second at most, sent with `tool=hearth` and no email.
  [E-utilities](https://www.ncbi.nlm.nih.gov/books/NBK25499/).
- Reddit: application-only OAuth with optional `[adapters.reddit]` `client_id` and
  `client_secret`, then serial `/api/morechildren` requests in batches of at most 100 IDs.
  The token is reused in memory until its reported expiry, with a small renewal margin.
  Without credentials the adapter does not probe anonymous JSON endpoints; the browser
  classifies the public page and a block names the configuration keys.
  [API documentation](https://www.reddit.com/dev/api/#GET_api_morechildren).
- arXiv papers: Atom supplies the version's authors, submission and revision dates and
  any journal reference. A pinned version also consults the latest entry for the total
  and labels any publication details taken from that entry with its version number.
  The existing OpenAlex work lookup supplies a journal reference and DOI only when the
  same work lists both the exact arXiv DOI and the journal's published edition.
- bioRxiv and medRxiv abstract pages: the version, title, byline, abstract, disclosures and
  links come from the page read. If its HTML is unavailable, the publisher's public
  `/details` record supplies the requested revision's byline and abstract. The
  [public /pubs record](https://api.biorxiv.org/) adds the matching journal and DOI.
  Full-text, PDF, history and metrics addresses keep their own readers.
- Hacker News: the complete Algolia item tree from `/api/v1/items/<id>`.
  [API documentation](https://hn.algolia.com/api).
- Stack Exchange: API 2.3 question and paginated answer endpoints with `filter=withbody`,
  followed by paginated comments for batches of up to 100 post IDs. The parser includes
  the ten highest-scored comments under each question or answer. Requests respect
  `has_more`, `backoff` and quota exhaustion. Optional `[adapters.stackexchange] api_key`
  raises the API quota; the key is removed from capture URLs.
  [Question](https://api.stackexchange.com/docs/questions-by-ids),
  [answer](https://api.stackexchange.com/docs/answers-on-questions), and
  [comment](https://api.stackexchange.com/docs/comments-on-posts) documentation.
- GitHub: raw source files, REST READMEs, issues and PR discussion, review comments and
  reviews. Explicit repository `#readme` URLs use the README endpoint. Repository
  homepages render in the browser and spend no API quota; their reading is built from
  the page itself (`engine/adapters/github_repo.py`): a header of the About facts, the README, the
  top-level names. Folder pages (`/tree/<ref>/<path>`) are read the same way
  (`engine/adapters/github_tree.py`): the folder's names and its README. PR `/files` and `/commits` views also use the browser. Pagination stays on the HTTPS API origin.
  Optional `[adapters.github] credentials` names a Keychain item or the GitHub CLI.
  A nonempty variable named by `token_env` takes precedence. Only the HTTPS API origin
  receives the token. See [configuration](../../../../docs/CONFIGURATION.md).
  [Contents](https://docs.github.com/en/rest/repos/contents) and
  [comments](https://docs.github.com/en/rest/issues/comments) documentation.
- Hugging Face: model and dataset cards from the Hub API (`api/models/<id>`,
  `api/datasets/<id>`) and the card's `raw/main/README.md`. The header states licence,
  access gate, languages, base model, papers, parameter count and tags; the README
  follows without its front matter. A repository the API does not serve continues to the
  browser, and so do file, commit, discussion and viewer pages.
  [API documentation](https://huggingface.co/docs/hub/api).
- npm: compact `/<package>/latest` metadata, without downloading all historical versions.
  When that response omits README content, a jsDelivr file manifest for that exact published
  version identifies the root README, which is fetched as one file. An unavailable README leaves the release metadata readable in main mode. Explicit npm version views use the browser.
  [Registry](https://github.com/npm/registry/blob/main/docs/REGISTRY-API.md),
  [file API](https://github.com/jsdelivr/data.jsdelivr.com), and
  [CDN](https://www.jsdelivr.com/documentation) documentation.
- PyPI: public registry JSON with project description, version, first upload date, Requires-Python and links. Explicit version
  views use the browser. The project document is read under a 32 MB cap, not the direct
  reader's 5 MB for JSON: it lists every file of every release (aiohttp's: 9.5 MB).
  [API documentation](https://docs.pypi.org/api/json/).
- The registries' own latest-metadata addresses of a package (`pypi.org/pypi/<name>/json`,
  `registry.npmjs.org/<name>` and `/<name>/latest`) give a compact release record in main mode. Project pages also retain their README or description. One
  version's metadata (`/pypi/<name>/<version>/json`, `registry.npmjs.org/<name>/<version>`)
  is read as it is.

Source files are fenced; READMEs and Markdown files remain readable Markdown, with any
front matter fenced as YAML. HTML inside a README, a Markdown file, a PyPI or npm
description or a Hugging Face card becomes Markdown first (`readme_html.py`): links keep
their text and target, paragraphs, line breaks, headings, emphasis, code, lists, tables
and `<details>` keep their content, comments go, and fenced, indented and inline code
are left alone. With images off, an image inside a link or a heading (a badge, a logo)
goes there; other images follow the rule below. With images off, an image alone on its line keeps a label
(`[Image: alt]`), so a section that is only a figure is not empty; badges inside links
stay out. Each supplied Markdown fragment closes any unfinished code fence before the next
comment or generated link.
Parsers validate API payloads, reuse the engine's Markdown emitter for HTML fragments,
resolve links, and respect output options. API tokens and secrets are never part of a
capture. All direct and token responses share the bounded body reader and connected-address
check. Tests use synthetic payloads with documented shapes; real captures belong only in
the runtime eval directory.

## Official public records

Use the ordinary page URL with `scrape`, or read it among the results of `evidence`. Each entry below describes the main view. Use a full-page read for the publisher's complete text. The Markdown includes the source, its record date or observation period, identifying fields, a short outline and a link to the native data. Selection allows 4,950 characters of fields, a 280-character title and a 480-character outline plus Markdown and the source link. The usual tool reply budget still applies.

| Publisher and accepted page | Fields in the reading | Request limit and documentation |
|---|---|---|
| NWS point forecast at `forecast.weather.gov/MapClick.php` with `lat/lon` or the ordinary `textField1/textField2` point form | Place, forecast office and grid, issue time, dated day/night periods and their detailed forecasts. A point lookup supplies the grid for a second request. | NWS keeps the threshold private. Hearth spaces requests to the API by at least one second. [Access and terms](https://www.weather.gov/documentation/services-web-api) |
| NWS nationwide alert text at `www.weather.gov/wwamap/wwatxtget.php?cwa=usa&wwa=<event>` or `api.weather.gov/alerts/active?area=<state>` | Feed update time and count, up to eight alert records with areas, sent/expiry times, identifiers and excerpts of conditions and instructions. | NWS recommends at least 30 seconds between alert polls. Hearth spaces them across filters and preserves the separate forecast pacing. Alerts are cached for up to 30 seconds and forecasts for 300. [Alert distribution](https://www.weather.gov/documentation/services-web-alerts) |
| NHTSA vehicle `/vehicle/<year>/<make>/<model>[/trim…]#recalls` or `api.nhtsa.gov/recalls/recallsByVehicle` with make, model and modelYear | Model-year campaign count and IDs, newest first, reported date, affected component, the park-it, park-outside and over-the-air flags, consequence and remedy. Every campaign keeps its heading and flags; text that does not fit is named with a campaign address, and a query naming fields (`Remedy parkOutSide`) returns them for every campaign. A vehicle's repair status requires its VIN. | One request per second locally. The dataset documentation gives no numerical quota. [Datasets and APIs](https://www.nhtsa.gov/nhtsa-datasets-and-apis) · [Terms](https://www.nhtsa.gov/node/32151) |
| CPSC `www.cpsc.gov/Recalls/<year>/<slug>` | Exact recalled product, recall number, publication and recall dates, units, hazards, injuries and remedy. The recall date comes from the record even when the URL uses a different fiscal year. | One request per second locally. The published retrieval guide describes an exact RecallURL filter. [Open data](https://www.cpsc.gov/Data) · [Retrieval guide](https://www.cpsc.gov/s3fs-public/RecallRetrievalWebServicesProgrammersGuide20180917.pdf) |
| DailyMed `/dailymed/drugInfo.cfm?setid=<uuid>` or `/dailymed/fda/fdaDrugXsl.cfm?setid=<uuid>` | Label title, SPL set ID, version, effective date, complete short sections and section outline. Dosage table rows keep their population with their directions. Long sections remain available in the original. | One request per second locally. NLM provides a public read-only label service. Rights can vary by material. [Web services](https://dailymed.nlm.nih.gov/dailymed/app-support-web-services.cfm) · [NLM policies](https://www.nlm.nih.gov/web_policies.html) |
| PubMed `pubmed.ncbi.nlm.nih.gov/<PMID>/` | Dated citation, journal, authors, DOI/PMC IDs, structured abstract excerpts and publisher copyright statement when supplied. | E-utilities allows three requests per second without a key. Hearth sends its tool name and spaces requests by at least one third of a second. Abstract rights can belong to publishers. [NLM usage limits](https://support.nlm.nih.gov/kbArticle/?pn=KA-05317) · NCBI usage and copyright policies (the Policies page under About on ncbi.nlm.nih.gov) |
| ClinicalTrials.gov `/study/<NCT-ID>` or `/ct2/show/<NCT-ID>` | Registry ID, recruitment status and verification month, update and processing dates, sponsor, enrollment, design, completion dates and complete primary outcomes. Posted primary tables name each arm, value, unit and comparison, including estimates, intervals and p-values when supplied. The field budget applies to whole outcomes and the record counts omissions. | One request every two seconds locally. The public v2 specification consulted here gives no numerical quota. [API](https://clinicaltrials.gov/data-api/api) · [Data-use conditions](https://clinicaltrials.gov/about-site/terms-conditions) |
| SEC `www.sec.gov/edgar/browse/?CIK=<number>` or `data.sec.gov/api/xbrl/companyfacts/CIK<10 digits>.json` | The company page lists dated recent and periodic filings with accessions and links. Company facts gives selected annual US-GAAP/IFRS amounts, fiscal periods, units, filing dates and accessions. Full filing URLs continue to serve the filing. | SEC publishes a total limit of ten requests per second. Hearth applies a 0.1-second floor to its data host. Multiple unrelated applications on one network must share the publisher's limit. [Data APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · [Fair access and identification](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) |
| Treasury `…/interest-rates/TextView?type=daily_treasury_yield_curve&field_tdr_date_value_month=YYYYMM` | Month, latest observation date, dated yields labelled by maturity and expressed in percent, latest dates first. | One request per second locally. Treasury documents public GET access by month. [XML feed and access instructions](https://home.treasury.gov/treasury-daily-interest-rate-xml-feed) |
| BLS `data.bls.gov/timeseries/<seriesID>` | Series ID, observation month, values and footnotes. The U.S. unemployment series includes percent units. For the all-items CPI-U, the 12-month change compares the same month in the two calendar years and identifies missing observations. | BLS v1 allows 25 queries per day and 50 requests per 10 seconds. Hearth requests one series at a time, spaces requests by at least one second and reserves at most 25 in a rolling 24 hours per Hearth home, including across daemon restarts. [API limits](https://www.bls.gov/developers/api_faqs.htm) · [Reuse policy](https://www.bls.gov/bls/linksite.htm) |
| Federal Register `/documents/YYYY/MM/DD/<document-number>[/slug]` | Document number, publication date, agency, type, citation, docket identifiers, RINs, CFR references, pages, effective/comment dates and abstract where present. Full text with headings, tables and footnotes, plus the official published PDF link. | One request per second locally. The public v1 documentation consulted here specifies no numerical quota. [API](https://www.federalregister.gov/developers/documentation/api/v1) · [Republication and legal status](https://www.federalregister.gov/reader-aids/government-policy-and-ofr-procedures/about-this-site) |
| Nasdaq quote `www.nasdaq.com/market-activity/stocks/<symbol>`, and `/etf/<symbol>` or `/funds-and-etfs/<symbol>` | The as-of line first: last trade time, market open or closed, real-time or not, read time. Then last sale with change, previous close, and every non-blank entry of Nasdaq's summary record under its own label (market cap, P/E, forward P/E, EPS, dividend, yield, ex-dividend and pay dates, 52-week high/low, volume, exchange, sector, industry, 1-year target), and the next earnings date when the record names one. A field the record lacks is left out and named on one line; nothing is computed. | The page's own two requests, `api.nasdaq.com/api/quote/<SYMBOL>/info` then `/summary`, with `assetclass=stocks` or `etf`; one request per second locally. If `summary` fails the last sale still reads. No published limit or API documentation. |
| Nasdaq earnings calendar `www.nasdaq.com/market-activity/earnings` (Nasdaq's current day) or `?date=YYYY-MM-DD` | The record's own date and company count, then one table sorted by market cap, largest first: time (before open, after close, not supplied), symbol, company, market cap, fiscal quarter, consensus EPS forecast, number of estimates, last year's EPS, and for past days reported EPS and % surprise. Rows past the field budget are the smallest; the reply counts them and the publisher data link has every row. | `api.nasdaq.com/api/calendar/earnings[?date=]`, as the page requests it; one request per second locally. A record dated other than the requested day is not used. |
| SEC insider report `www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK=<number>` with the page's own `type`, `dateb`, `owner` and `start` | Issuer, CIK, transaction count and date range, newest first: date, reporting owner, relationship (from the report's owner list), form with amendments marked, SEC transaction code with its meaning in a word, acquired or disposed, shares of each line, shares owned after, direct or indirect, security. Lines of one filing for the same owner, day and type share a row. The next and previous page of the report are links this record also reads. The report has no prices; the reply links the Form 4 listing that has them. | The same SEC page, read directly; 0.1-second floor on the host, as for the other SEC records. The report refuses a ticker in `CIK` (HTTP 422, 2026-11-26); `CIK=<ticker>` alone resolves through `www.sec.gov/files/company_tickers.json` to one CIK. |
| openFDA drug label `api.fda.gov/drug/label.json` with `search`, `sort=effective_time:desc` and `limit=1` | Effective date, version, labeler and whether it is the original packager (`openfda.is_original_packager`, set only on the maker's label), application numbers, set ID and the DailyMed address of the label of record; the boxed warning, indications, dosage, dosage forms, contraindications, warnings and precautions (or the older warnings and precautions sections), the opening of adverse reactions, drug interactions, use in specific populations and overdosage, in paragraphs of about 900 characters named by their section; the other sections named, not shown. Read whole, past the usual field budget. | No key. Hearth spaces requests by one second. Each answer names openFDA's terms and licence and says its results are unvalidated. [Label API](https://open.fda.gov/apis/drug/label/) · [Terms](https://open.fda.gov/terms/) · [License](https://open.fda.gov/license/) |
| openFDA drug recalls `api.fda.gov/drug/enforcement.json` with `search`, `sort=report_date:desc` and `limit` | Match count and data update date, then report date, class, status, firm, product, reason and recall number for each report, newest first; 15 shown, the rest counted. | As for labels. [Enforcement API](https://open.fda.gov/apis/drug/enforcement/) |
| USGS earthquakes `earthquake.usgs.gov/fdsnws/event/1/query` with `format=geojson`, `starttime` and the documented time, magnitude, box (`minlatitude`…), circle (`latitude`, `longitude`, `maxradiuskm`), `orderby` and `limit` controls | Event count and generation time, then magnitude, UTC time, place, depth, review status and event page for each event in the query's order; 25 shown, and a note when the query's `limit` may hide more. Cached for five minutes. | One request per second locally. Public domain. [Event service](https://earthquake.usgs.gov/fdsnws/event/1/) |
| ECB reference rates `data-api.ecb.europa.eu/service/data/EXR/D.<CUR>[+<CUR>…].EUR.SP00.A` with `format=jsondata` and `lastNObservations`, `startPeriod` or `endPeriod` | Each currency per euro with its observation dates, newest first, the reciprocal marked as computed, and the ECB's note on the 2.15 pm C.E.T. reference rate; a daily reference rate, not a trading quote. Cached for an hour. | One request per second locally. [Data portal API](https://data.ecb.europa.eu/help/api/overview) |
| openFDA drug shortages `api.fda.gov/drug/shortages.json` with `search`, `sort=update_date:desc` and `limit` | Match count and data date, then status, update date, presentation, company, availability, reason and first posting for each report, most recently updated first. | As for labels. |
| PubMed search `eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi` with `db=pubmed`, `term`, `retmode=json` and optional `sort` and `retmax` | Match count and PubMed's translation of the query, then PMID, publication date, journal, title and DOI of each record in the search's order, from `esummary.fcgi` read in the same record. | E-utilities allows three requests a second without a key; hearth sends its tool name and spaces requests by a third of a second, the summaries a second after the search. [E-utilities](https://www.ncbi.nlm.nih.gov/books/NBK25497/) |
| GitHub latest release `api.github.com/repos/<owner>/<repo>/releases/latest` | Tag, release name, publication date, the release notes' address and their opening. | GitHub's anonymous API quota (60 requests an hour) and its cool-down. [Releases API](https://docs.github.com/en/rest/releases/releases) |
| GitHub repository search `api.github.com/search/repositories` with `q`, `sort`, `order`, `per_page` | Owner/name, description and stars of each repository, as ranked. | GitHub's unauthenticated search quota and the cool-down. [Search API](https://docs.github.com/en/rest/search/search) |
| League scoreboard `site.api.espn.com/apis/site/v2/sports/<sport>/<league>/scoreboard` with optional `dates=YYYYMMDD` | Score or matchup, status and start time in UTC and Eastern time for each game. Cached for a minute. | ESPN's public JSON, read without a key; one request per second locally. |
| Freddie Mac survey file `www.freddiemac.com/pmms/docs/PMMS_history.csv` | The latest week first, five weeks of 30- and 15-year fixed averages, and the week a year earlier. | One request per second locally. |
| Federal Reserve `federalreserve.gov/monetarypolicy/openmarket.htm` and `/fomccalendars.htm` | The current target range with the date of its last change and the page's "Last Update"; the next FOMC meeting, the last one held and later ones. | One request per second locally. |
| Federal Register search `www.federalregister.gov/api/v1/documents.json` with `conditions[agencies][]`, `conditions[term]`, `conditions[type][]`, publication-date bounds, `order`, `per_page` | Count and window, then date, type, title, document number, agencies and link, newest first; an empty window is said in words. | As for Federal Register documents. |

The Federal Register's `body_html_url` includes headings, tables with rows and cells, and
links between numbered notes and their references. This lets the same Markdown reader
retain the structure of the document. The companion URL must match the publisher, document
number and publication date. If the companion is unavailable or runs out of time, the
reply keeps the record and the official PDF link and says the full text was not read.
Otherwise, a plain scrape shows the record and the opening of the outline. Query, section,
offset and file output address the full document, including in `mode=full`.

### Search pages and data addresses

The following addresses also work in the default `main` mode. Use `mode=full` to read the original page or payload when you need details outside the summary. The Federal Register adapter reads the full text in both modes.

| Publisher | Other ways to reach the record |
|---|---|
| NWS | API `/points/<lat>,<lon>` and `/gridpoints/<office>/<x>,<y>/forecast`. A zone forecast at `MapClick.php?zoneid=…` or native `/zones/forecast/<zone>/forecast` retains the zone and its temperature ranges. The beta site's `/forecast/state/<state>/alerts` and native `/alerts/active?area=<state>` select a state. The native `event` filter selects a nationwide alert type. |
| NHTSA | The recall form submits `/recalls?vymm=<year make model>`. The service's make list for that year distinguishes multiword makes from multiword models. `/recalls?nhtsaId=<campaign>` and the native `/recalls/campaignNumber?campaignNumber=…` select a campaign. A plain vehicle overview keeps its other safety information. |
| CPSC | A `/recall-products/<category>` page with one recall and no next page identifies that notice. The native JSON service accepts `RecallURL`, `RecallNumber`, or `ProductName` with optional `RecallDateStart` and `RecallDateEnd`. Product searches retain each notice's product and remedy. |
| DailyMed | `/dailymed/lookup.cfm?setid=…` and `/dailymed/services/v2/spls/<setid>.xml`. A pinned lookup version must agree with the SPL version before Hearth uses the current record. |
| PubMed | E-utilities `/entrez/eutils/efetch.fcgi?db=pubmed&id=<PMID>&retmode=xml` for a single PMID. |
| ClinicalTrials.gov | `/api/v2/studies/<NCT-ID>` for a study. The search form's `cond`, `intr` and `term` map to `query.cond`, `query.intr` and `query.term` at `/api/v2/studies`, which also takes `filter.geo=distance(<lat>,<lon>,<n>mi)` for studies near a point and the registry's facets (`aggFilters=ages:adult`). The list gives each study's phase, sponsor, last update and the site nearest a searched point. The reading preserves registry order, filters, page boundaries and continuation. Titles and status stay with their NCT ID. |
| SEC | `/edgar/browse/?CIK=<ticker>`, the legacy `/cgi-bin/browse-edgar?action=getcompany&company=…` form, and `data.sec.gov/submissions/CIK….json`. Names and tickers must resolve to one issuer in the SEC directory. A filing's archive `<accession>-index.htm[l]` selects annual XBRL facts from that exact accession. The filing document still supplies the statements and notes. |
| Treasury | Treasury's `pages/xml?data=daily_treasury_yield_curve` and `TextView?type=daily_treasury_yield_curve` accept an explicit month (`field_tdr_date_value_month=YYYYMM`) or year (`field_tdr_date_value=YYYY`). Recent observations show dates, maturities and percentages together. The undated archive keeps its original reading. |
| BLS | Native v1 `/publicAPI/v1/timeseries/data/<seriesID>`, CPI and jobs releases (`cpi.nr0.htm`, `empsit.nr0.htm`), their dated archives, CPI Tables 1 and 5 (`cpi.t01.htm`, `cpi.t05.htm`), `/cpi/news.htm` and `/cpi/latest-numbers.htm`. Releases retain their publication date and reference month. Current CPI pages quote the published all-items CPI-U 12-month change from Table 5 when that table is available. A missing comparison keeps its month alongside the most recent published value. Historical releases use their own text. A native v1 request with an exhausted local allowance returns a refusal. |
| Federal Register | Native `/api/v1/documents/<document-number>.json`. The document number and, for dated page URLs, publication date must match the record. |

openFDA answers HTTP 404 with `NOT_FOUND` when a search matches nothing; the label, recall and shortage records read that as "openFDA has no ... matching this search", an answer, and any other 404 as a failure. The machine's host restrictions and pacing apply to every request. HTTP 429 uses the adapter cooldown described above. Missing or mismatched records fall back to the original URL. SEC, NWS and Open Library receive a generic `hearth/<version>` User-Agent by default. The optional top-level `[official_sources] contact` setting in `config.toml` adds the user's contact address for those publishers only. An explicit refusal without a configured address names the setting. These requests use one HTTP hop so the contact stays at the intended endpoint. The Nasdaq records and the SEC insider report send only the generic User-Agent, never the contact; a refusal there leaves the ordinary page read in place. A quote is cached for at most a minute, an earnings calendar or insider report for at most an hour.

`finance_records(question)` in `hearth/answers/records/finance_records.py` names the addresses above that answer a plain question about a US-listed company's quote or valuation, its next earnings date, the earnings calendar of a named day or week, or its insider transactions. Symbols come from the question's own words (`$NVDA`, `NASDAQ: COST`, a bare `MSFT`) or from the SEC's ticker record when the caller passes it; nothing is guessed. It is the first helper of `hearth/answers/records/publisher_records.py`, whose other helpers name the OpenAlex, ClinicalTrials.gov, PubMed, openFDA, NWS, USGS, ECB, BLS, Federal Reserve, Freddie Mac, ESPN, Federal Register, PyPI, npm and GitHub records here for a plain question about each; `evidence` reads them first (docs/DESIGN.md section 10, Publisher records named by the question).

## Research records

Use ordinary `scrape` in main mode. Records report the UTC observation date and link to the source. Dates alongside an individual publication, package, filing or index update belong to that record. These readers use public endpoints without account credentials. Limits and terms below were checked on 2026-11-23.

| Source | Supported addresses and fields | Access and limits |
|---|---|---|
| OpenAlex | A DOI resolver address, an OpenAlex work or author ID, or `/works` and `/authors` on the website or API with `search`, `filter`, `sort` and numbered pages. A work reports its citation count, date, authors and identifiers. Author matches show separate IDs, h-index, total citations, works count and last known institutions. A preprint and publication with the same normalized title and first-author ID share a line with two separate counts. | OpenAlex permits basic keyless queries from a shared IP budget. Its anonymous limits are 10 requests/s overall and 1/s for complex searches. Hearth spaces its index reader at one request/s and respects a 429. No cursor or paid budgets. [Authentication and limits](https://developers.openalex.org/api-reference/authentication) |
| arXiv | The advanced form accepts AND-connected title, abstract and all-field terms, optional archive checkboxes, inclusive cross-listing and original-submission or last-update sorting. The native Atom query also accepts exact category codes and Boolean expressions. Entries link to the version and show v1 submission time, primary category and leading authors. | Descriptive metadata is CC0. The API requires one connection and at least three seconds between requests. The daemon shares that pacing with its existing paper reader. [Terms](https://info.arxiv.org/help/api/tou.html) · [Query syntax](https://info.arxiv.org/help/api/user-manual.html) |
| European Patent Office | EP linked-data publications and the Publication Server's native `document.xml` give the filing and publication dates, applicant at publication or proprietor at grant, and claim 1 in English when supplied, otherwise in the available language. Linked Data search covers EP publications by exact applicant, inclusive publication-date range, title or technical classification. | The Linked Data API and SPARQL service permit occasional lookups, with CC BY 4.0 attribution. Use the REST service for publication text. Its limits are 5 GB per rolling seven days per IP and approximately 1 Mbit/s. Hearth caps a document at 1 MB, spaces XML requests by nine seconds and reserves at most 5,000 per week per Hearth home. Other programs on the IP share the provider's limits. Bulk crawls skip this reader. [Linked Data terms and coverage](https://www.epo.org/en/searching-for-patents/data/linked-open-data) · [Fair use charter](https://www.epo.org/en/service-support/ordering/fair-use) |
| npm | Project page, registry metadata or latest-version address, `api.npmjs.org/downloads/point/last-week/<package>`, and website or registry search. The point API provides the count and its inclusive seven-day window. The search index supplies release date and a separately timestamped weekly metric. A package record joins the index only on exact name and version. | The open-source terms allow the public API and prohibit crawling the website. They prohibit unreasonable traffic and call five million requests in a month unreasonable. The reader uses registry, download and existing jsDelivr endpoints. Counts measure package downloads. [Terms](https://docs.npmjs.com/policies/open-source-terms/) · [Download count API](https://github.com/npm/registry/blob/main/docs/download-counts.md) |
| PyPI | Project page and latest project JSON. The earliest file upload dates the release. A field query reads the release record, including its declared Python requirement. License comes from SPDX, a distribution classifier or its legacy license field. Weekly downloads come from PyPI Stats, exclude known mirrors and carry their retrieval date. Per-version JSON keeps its original meaning. | PyPI requests considerate, cached use of its JSON API. PyPI Stats updates daily and requests cached results. Hearth reserves at most one statistics read per normalized package in 24 hours per Hearth home, including across restarts. It skips statistics during bulk crawls. A failed statistics read leaves the release readable. [PyPI terms](https://policies.python.org/pypi.org/Terms-of-Service/) · [PyPI API](https://docs.pypi.org/api/) · [PyPI Stats API and etiquette](https://pypistats.org/api/) |
| SEC EDGAR | Company browse/search with a CIK or ticker and a Form 3, 4 or 5 filter, numeric CIK with owner-only selection, or the native ownership XML. Up to three recent filings retain accession, date, reporting owners, derivative and non-derivative transactions, holding rows, prices, price notes and amendments. The issuer submissions endpoint without a form filter keeps its general filing list. | EDGAR publishes a 10 requests/s total limit. Hearth makes sequential, policy-checked archive requests and uses the optional contact for identification. The issuer and form in the XML must match the listing. Short filings leave space for longer ones. The reply identifies omitted rows by count and links to the filing. Missing detail leaves the filing and its link visible. [SEC data access and fair access policy](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) |
| Open Library | Edition and ISBN pages, an ISBN search form, Books API and edition JSON. Records preserve the edition's publication date as catalogued, credited authors and publishers when supplied, chapter headings and page numbers when present. An unlisted ISBN and an edition without contents produce different answers. | Public low-volume API. Anonymous callers get 1 request/s and identified callers 3/s. Hearth uses 1/s for both and sends identification only through the existing optional contact. Bulk crawls skip this reader. [API usage policy](https://openlibrary.org/developers/api) · [Edition data and contents](https://openlibrary.org/dev/docs/api/books) · [Catalog data rights](https://openlibrary.org/developers/licensing) |

### Example addresses

- [Most cited works with retrieval-augmented generation in the title since 2020](https://api.openalex.org/works?filter=title.search%3Aretrieval-augmented%20generation%2Cfrom_publication_date%3A2020-01-01&sort=cited_by_count%3Adesc&per_page=10)
- [Authors matching Yoshua Bengio](https://api.openalex.org/authors?search=Yoshua%20Bengio&per_page=3)
- [Five newest cs.CL results with memory and agents in the abstract](https://export.arxiv.org/api/query?search_query=cat%3Acs.CL%20AND%20abs%3Amemory%20AND%20abs%3Aagents&sortBy=submittedDate&sortOrder=descending&max_results=5)
- [Open Library ISBN search](https://openlibrary.org/search?isbn=9780201633610) and [npm search](https://www.npmjs.com/search?q=zod)
- [NVIDIA Forms 4 and 4/A](https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0001045810&type=4&owner=include)
- [EP 1739309 B1 with the proprietor and first claim](https://data.epo.org/linked-data/data/publication/EP/1739309/B1/-)

For EPO's Linked Data API use `/linked-data/data/publication/EP.json` with `min-publicationDate` and `max-publicationDate`. Optional filters are `applicantVC.fn`, `titleOfInvention`, `classificationIPCInventive` and `classificationCPCInventive`. For a word within the English title, the following bounded query works in the EPO SPARQL form or its native `/linked-data/query?query=…&output=json` address. Substitute the applicant in both places, the date bounds and the lowercase title term. The returned publication link leads to claim 1 when the Publication Server supplies claims. Some recent EP publications supply only bibliographic XML.

```sparql
PREFIX p: <http://data.epo.org/linked-data/def/patent/>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
SELECT DISTINCT ?pub ?title ?name ?published ?filed WHERE {
 ?app <http://www.w3.org/2006/vcard/ns#fn> "SNECMA" .
 ?pub p:applicantVC ?app ; p:publicationDate ?published ; p:titleOfInvention ?title ; p:application ?application .
 ?application p:filingDate ?filed .
 BIND("SNECMA" AS ?name)
 FILTER(?published >= "2017-01-01"^^xsd:date && ?published <= "2017-01-31"^^xsd:date && lang(?title)="en" && contains(lcase(str(?title)), "compressor"))
} ORDER BY DESC(?published) LIMIT 8
```

## Google files

`google_files.py` reads a publicly shared Doc, Sheet, Slides deck or Drive file from its export
address. Unlike the adapters above it returns the file's bytes to the ordinary format readers
(so row queries and saves work), and has no page fallback: the page holds none of the text.
Accepted addresses end in the file id, `/edit`, `/view`, `/preview`, `/copy`, `/htmlview` or
`/mobilebasic`, with or without `/u/N/`; `drive.google.com/open?id=` too. `?tab=` is ignored (the
whole document is read). Published `/d/e/…` and `/pub` addresses stay ordinary pages.

### Coverage decisions

- Google Scholar directs automated clients to its robots rules, and the measured Semantic Scholar anonymous requests returned 429. Crossref supplies DOI metadata and deposited citation links. Europe PMC focuses on biomedical literature. OpenAlex provided the requested cross-disciplinary citation and author statistics in one index. [Scholar help](https://scholar.google.com/intl/en/scholar/help.html) · [Semantic Scholar API](https://www.semanticscholar.org/product/api) · [Crossref REST API](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) · [Europe PMC REST service](https://europepmc.org/RestfulWebService)
- The USPTO Open Data Portal and PatentsView require API credentials. EPO OPS requires registration. Espacenet and European Patent Register web interfaces are for human users. Google Patents' robots rules disallow its search endpoints. Its permitted individual patent pages returned HTTP 503 on the tested US records. Coverage here is European publication and grant data. The owner in a publication may have assigned the patent later. [USPTO access](https://data.uspto.gov/apis/getting-started) · [PatentsView access](https://patentsview.org/apis/api-endpoints) · [OPS](https://www.epo.org/en/searching-for-patents/data/web-services/ops) · [Google Patents robots rules](https://patents.google.com/robots.txt)
- PyPI disabled anonymous XML-RPC package search after sustained excessive traffic. The supported PyPI entry points identify a project. [PyPI search status](https://warehouse.pypa.io/api-reference/xml-rpc.html)
- Open Library supplies edition-specific contents when contributors have entered them. The DDIA second-edition paperback ISBN had no matching record there or in the Library of Congress SRU catalog on the check date. The publisher block and the two different reported publication months remain unresolved. [Library of Congress catalog interfaces](https://www.loc.gov/standards/sru/resources/lcServers.html)
