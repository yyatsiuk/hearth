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
