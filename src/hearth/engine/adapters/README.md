# Public adapters

The router tries these public APIs before rendering the original URL. When an endpoint
is unavailable, malformed, rate-limited or blocked, the router reads the page through the
direct and browser tiers; an `ok` page is returned with the warning `site_api_unavailable`,
anything else returns the endpoint's own failure as an adapter document. A 404 or 410
from the endpoint is final (`not_found`). URLs the adapter cannot represent faithfully
continue to the browser. Adapter inputs are
retained as `AdapterCapture` values for offline parser evaluation.

Every adapter request passes through `FetchContext.fetch`, which consults the engine's
`EndpointCooldown` (`cooldown.py`) keyed by endpoint host. HTTP 429, a 403 with
`x-ratelimit-remaining: 0` or `retry-after`, a Stack Exchange 400 naming
`throttle_violation`, an adapter's "quota exhausted" error, or three consecutive timeouts
start a cool-down for as long as the server asks (capped at one hour; ten minutes when it
does not say). Until it ends, requests to that host fail immediately with the remembered
failure, so pages go straight to the direct and browser tiers instead of spending the
deadline on an exhausted API (measured 2026-11-17: 56 Stack Overflow pages timed out in
15 minutes once the anonymous quota was gone). 404 and 410 never start one; other hosts,
such as `raw.githubusercontent.com` while `api.github.com` cools, are unaffected. The
Reddit token request goes straight to the token endpoint and is not covered.

- Reddit: application-only OAuth with optional `[adapters.reddit]` `client_id` and
  `client_secret`, then serial `/api/morechildren` requests in batches of at most 100 IDs.
  The token is reused in memory until its reported expiry, with a small renewal margin.
  Without credentials the adapter does not probe anonymous JSON endpoints; the browser
  classifies the public page and a block names the configuration keys.
  [API documentation](https://www.reddit.com/dev/api/#GET_api_morechildren).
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
  the page itself (`engine/github_repo.py`): a header of the About facts, the README, the
  top-level names. Folder pages (`/tree/<ref>/<path>`) are read the same way
  (`engine/github_tree.py`): the folder's names and its README. PR `/files` and `/commits` views also use the browser. Pagination stays on the HTTPS API origin.
  Optional `[adapters.github] token_env` names an environment variable containing a token;
  the token is sent only to the GitHub API and is never part of a capture or config file.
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
  version identifies the root README, which is fetched as one file. Endpoint failures are
  reported, including missing READMEs. Explicit npm version views use the browser.
  [Registry](https://github.com/npm/registry/blob/main/docs/REGISTRY-API.md),
  [file API](https://github.com/jsdelivr/data.jsdelivr.com), and
  [CDN](https://www.jsdelivr.com/documentation) documentation.
- PyPI: public registry JSON with project description, version and links. Explicit version
  views use the browser. The project document is read under a 32 MB cap, not the direct
  reader's 5 MB for JSON: it lists every file of every release (aiohttp's: 9.5 MB).
  [API documentation](https://docs.pypi.org/api/json/).
- The registries' own latest-metadata addresses of a package (`pypi.org/pypi/<name>/json`,
  `registry.npmjs.org/<name>` and `/<name>/latest`) read as the package page does, version
  first, instead of as raw JSON whose version sits past the first 30,000 characters. One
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
| NHTSA vehicle `/vehicle/<year>/<make>/<model>[/trim…]#recalls` or `api.nhtsa.gov/recalls/recallsByVehicle` with make, model and modelYear | Model-year campaign count and IDs, newest first, reported date, affected component, consequence and remedy. A vehicle's repair status requires its VIN. | One request per second locally. The dataset documentation gives no numerical quota. [Datasets and APIs](https://www.nhtsa.gov/nhtsa-datasets-and-apis) · [Terms](https://www.nhtsa.gov/node/32151) |
| CPSC `www.cpsc.gov/Recalls/<year>/<slug>` | Exact recalled product, recall number, publication and recall dates, units, hazards, injuries and remedy. The recall date comes from the record even when the URL uses a different fiscal year. | One request per second locally. The published retrieval guide describes an exact RecallURL filter. [Open data](https://www.cpsc.gov/Data) · [Retrieval guide](https://www.cpsc.gov/s3fs-public/RecallRetrievalWebServicesProgrammersGuide20180917.pdf) |
| DailyMed `/dailymed/drugInfo.cfm?setid=<uuid>` or `/dailymed/fda/fdaDrugXsl.cfm?setid=<uuid>` | Label title, SPL set ID, version, effective date, complete short sections and section outline. Dosage table rows keep their population with their directions. Long sections remain available in the original. | One request per second locally. NLM provides a public read-only label service. Rights can vary by material. [Web services](https://dailymed.nlm.nih.gov/dailymed/app-support-web-services.cfm) · [NLM policies](https://www.nlm.nih.gov/web_policies.html) |
| PubMed `pubmed.ncbi.nlm.nih.gov/<PMID>/` | Dated citation, journal, authors, DOI/PMC IDs, structured abstract excerpts and publisher copyright statement when supplied. | E-utilities allows three requests per second without a key. Hearth sends its tool name and spaces requests by at least one third of a second. Abstract rights can belong to publishers. [NLM usage limits](https://support.nlm.nih.gov/kbArticle/?pn=KA-05317) · NCBI usage and copyright policies (the Policies page under About on ncbi.nlm.nih.gov) |
| ClinicalTrials.gov `/study/<NCT-ID>` or `/ct2/show/<NCT-ID>` | Registry ID, recruitment status and verification month, update and processing dates, sponsor, enrollment, design, completion dates and primary outcomes. A note identifies the field selection and shortened descriptions. | One request every two seconds locally. The public v2 specification consulted here gives no numerical quota. [API](https://clinicaltrials.gov/data-api/api) · [Data-use conditions](https://clinicaltrials.gov/about-site/terms-conditions) |
| SEC `www.sec.gov/edgar/browse/?CIK=<number>` or `data.sec.gov/api/xbrl/companyfacts/CIK<10 digits>.json` | The company page lists dated recent and periodic filings with accessions and links. Company facts gives selected annual US-GAAP/IFRS amounts, fiscal periods, units, filing dates and accessions. Full filing URLs continue to serve the filing. | SEC publishes a total limit of ten requests per second. Hearth applies a 0.1-second floor to its data host. Multiple unrelated applications on one network must share the publisher's limit. [Data APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · [Fair access and identification](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data) |
| Treasury `…/interest-rates/TextView?type=daily_treasury_yield_curve&field_tdr_date_value_month=YYYYMM` | Month, latest observation date, dated yields labelled by maturity and expressed in percent, latest dates first. | One request per second locally. Treasury documents public GET access by month. [XML feed and access instructions](https://home.treasury.gov/treasury-daily-interest-rate-xml-feed) |
| BLS `data.bls.gov/timeseries/<seriesID>` | Series ID, observation month, values and footnotes. The U.S. unemployment series includes percent units. For the all-items CPI-U, the 12-month change compares the same month in the two calendar years and identifies missing observations. | BLS v1 allows 25 queries per day and 50 requests per 10 seconds. Hearth requests one series at a time, spaces requests by at least one second and reserves at most 25 in a rolling 24 hours per Hearth home, including across daemon restarts. [API limits](https://www.bls.gov/developers/api_faqs.htm) · [Reuse policy](https://www.bls.gov/bls/linksite.htm) |
| Federal Register `/documents/YYYY/MM/DD/<document-number>[/slug]` | Document number, publication date, agency, type, citation, pages, effective/comment dates and abstract where present, and link to the official published PDF. | One request per second locally. The public v1 documentation consulted here specifies no numerical quota. [API](https://www.federalregister.gov/developers/documentation/api/v1) · [Republication and legal status](https://www.federalregister.gov/reader-aids/government-policy-and-ofr-procedures/about-this-site) |

### Search pages and data addresses

The following addresses also work in the default `main` mode. Use `mode=full` to read the original page or payload when you need details outside the summary.

| Publisher | Other ways to reach the record |
|---|---|
| NWS | API `/points/<lat>,<lon>` and `/gridpoints/<office>/<x>,<y>/forecast`. A zone forecast at `MapClick.php?zoneid=…` or native `/zones/forecast/<zone>/forecast` retains the zone and its temperature ranges. The beta site's `/forecast/state/<state>/alerts` and native `/alerts/active?area=<state>` select a state. The native `event` filter selects a nationwide alert type. |
| NHTSA | The recall form submits `/recalls?vymm=<year make model>`. The service's make list for that year distinguishes multiword makes from multiword models. `/recalls?nhtsaId=<campaign>` and the native `/recalls/campaignNumber?campaignNumber=…` select a campaign. A plain vehicle overview keeps its other safety information. |
| CPSC | A `/recall-products/<category>` page with one recall and no next page identifies that notice. The native JSON service accepts `RecallURL`, `RecallNumber`, or `ProductName` with optional `RecallDateStart` and `RecallDateEnd`. Product searches retain each notice's product and remedy. |
| DailyMed | `/dailymed/lookup.cfm?setid=…` and `/dailymed/services/v2/spls/<setid>.xml`. A pinned lookup version must agree with the SPL version before Hearth uses the current record. |
| PubMed | E-utilities `/entrez/eutils/efetch.fcgi?db=pubmed&id=<PMID>&retmode=xml` for a single PMID. |
| ClinicalTrials.gov | `/api/v2/studies/<NCT-ID>` for a study. The search form's `cond`, `intr` and `term` map to `query.cond`, `query.intr` and `query.term` at `/api/v2/studies`. The reading preserves registry order, filters, page boundaries and continuation. Titles and status stay with their NCT ID. |
| SEC | `/edgar/browse/?CIK=<ticker>`, the legacy `/cgi-bin/browse-edgar?action=getcompany&company=…` form, and `data.sec.gov/submissions/CIK….json`. Names and tickers must resolve to one issuer in the SEC directory. A filing's archive `<accession>-index.htm[l]` selects annual XBRL facts from that exact accession. The filing document still supplies the statements and notes. |
| Treasury | Treasury's `pages/xml?data=daily_treasury_yield_curve` and `TextView?type=daily_treasury_yield_curve` accept an explicit month (`field_tdr_date_value_month=YYYYMM`) or year (`field_tdr_date_value=YYYY`). Recent observations show dates, maturities and percentages together. The undated archive keeps its original reading. |
| BLS | Native v1 `/publicAPI/v1/timeseries/data/<seriesID>`, CPI and jobs releases (`cpi.nr0.htm`, `empsit.nr0.htm`), their dated archives, CPI Tables 1 and 5 (`cpi.t01.htm`, `cpi.t05.htm`), `/cpi/news.htm` and `/cpi/latest-numbers.htm`. Releases retain their publication date and reference month. Current CPI pages quote the published all-items CPI-U 12-month change from Table 5 when that table is available. A missing comparison keeps its month alongside the most recent published value. Historical releases use their own text. A native v1 request with an exhausted local allowance returns a refusal. |
| Federal Register | Native `/api/v1/documents/<document-number>.json`. The document number and, for dated page URLs, publication date must match the record. |

The machine's host restrictions and pacing apply to every request. HTTP 429 uses the adapter cooldown described above. Missing or mismatched records fall back to the original URL. The SEC and NWS services receive a generic `hearth/<version>` User-Agent by default. The optional top-level `[official_sources] contact` setting in `config.toml` adds the owner's address for those two publishers only. An explicit refusal without a configured address names the setting. These requests use one HTTP hop so the contact stays at the intended endpoint.
