# Read through a connected browser

`hearth scrape URL --browser connected` reads one HTML page using a Chrome profile's
existing sign-in. The extension opens an inactive tab, lets JavaScript render, captures
the document, closes its tab, and sends the snapshot through Hearth's existing extractor.
In the default per-site mode, the MCP `scrape` tool accepts `browser="connected"` after the operator enables
`[connected_browser] allow_mcp = true` in configuration (default false).

The default setup requires an explicit read request. The user connects the profile
and chooses each exact site origin. Two
opt-in lists, empty by default, let an ordinary scrape use the profile on its own: after
a login wall and after a visitor check. A site may still present a login or
human-verification challenge. Hearth does not click it.

## Read any site in your profile

Run `hearth browser access on`. In your Chrome, open `chrome://extensions` and turn on
**Developer mode**. Click **Load unpacked** and select the folder Hearth printed.
Any local agent that can call Hearth can then read unprotected HTTP(S) pages as you
while Chrome runs with the extension loaded. This includes account-specific text on ordinary sites.
Hearth connects automatically, including after sleep and updates. **Disconnect** pauses
access until you click **Connect** or restart Chrome. Any-site mode includes MCP access
unless you explicitly set `connected_browser.allow_mcp = false`. The default is per-site
access because loading the extension alone should not open the whole profile to agents.

An explicit connected scrape opens the requested page. An ordinary single scrape tries
the public reader first. A genuine login wall or a subscription preview, including an explicit subscriber-only cutoff, can
trigger one read of that same URL before public recovery. A redirect to another page ends
the automatic read. A preview that persists in Chrome is labelled.

A visitor check a person can pass (Cloudflare, DataDome, PerimeterX or a press-to-proceed
page) and a plain HTTP 403 refusal of the public reader trigger the same single read,
before browser recovery. The public reader is a separate Chrome with an empty profile;
your own Chrome, which carries the site's cookies, is often shown the page instead. That
read may settle on another address of the same origin and never on another origin. If
your Chrome is shown a recognized check too, Hearth lets the same inactive tab wait
for a page-initiated navigation or reload within the existing read deadline. If the
check persists, the public result stands and says so. Hearth presses and solves nothing.

Two more public results get the same single read, both measured on 2026-11-23. A site
that ends the public reader's HTTP/2 stream (`net::ERR_HTTP2_PROTOCOL_ERROR`): a shop did
so on every product page and served the same pages to the user's Chrome. And a page the
public reader could only return as a loading shell (an `incomplete:` warning): an airline
page held 6 words there and 1,681 through the user's Chrome. For a loading shell the
reading from your Chrome replaces the public one only when it holds more words. Other
network failures and timeouts stay errors. A rate limit (HTTP 429 or a `Retry-After`) and a failed connection
stay on the public route: the site asked to wait. Each automatic read takes one slot of
the hourly limits below, and when they are used up the public ladder continues as
before. Pages supplied to `evidence(urls=…)` get the same retry,
up to two attempts in sequence within the call's `wait_s` and the shared hourly limits.
In any-site mode, both named evidence pages and `batch_scrape` offer a qualifying public
result to Chrome before using an archived copy. A copy still carries its source label.
Batch calls use the same CLI and MCP access rules as a single scrape.
Retries run one at a time while public reads continue, with up to ten attempts per
batch within its 120-second deadline and the shared hourly limits. A page skipped
at a limit keeps its public result and says why, with the suggestion to read that
address alone. Search results, crawl, map, library sync and `browser="public"` use the
public profile. The usual input, draft and frame omissions apply and returned page
content is delimited as untrusted. Page scripts run as you and visits can appear in
your history.

In either access mode, if both readers meet a check, Hearth remembers the origin for
10 minutes, up to 256 origins per daemon. Another read in that window returns the remembered block or a
cached copy of that URL without asking the site or opening a tab. The reply gives the
age of the check and asks the person to open the page once in Chrome or run
`hearth unlock URL`, then retry. `--fresh` (MCP `fresh=true`), an explicit
`--browser connected` read and a newly saved unlock pass can try again immediately.
A successful live read clears the record.

The [protected rules](../src/hearth/connected_browser/protected.toml) cover selected
financial institutions and payments, mail and messaging, identity and cloud consoles,
password managers, patient portals, tax services, private documents and storage,
assistant chats, and employee and equity accounts. They include the government hosts
where a person signs in to an account or files something (login.gov, my.uscis.gov, the
IRS account hosts, GOV.UK accounts and others), the `.mil` and `.bank` namespaces and a
patient-portal hostname label. Public government information sites are not protected:
they hold no personal records, and the public reader meets a bot check on several of
them. A domain entry covers its subdomains. The number in the popup counts rules, including patterns covering many hosts.
This is a seatbelt. An unfamiliar provider, a custom domain, or a sensitive path on a
shared host can fall outside the list. The rules apply to pages and redirects. Page
scripts may fetch resources from other hosts. Add your own domains where needed.

```toml
[connected_any_site]
enabled = true
also_protect = ["private.example"]
allow_protected = []       # exact host exceptions to built-in rules
protect_builtin = true     # false disables only the shipped rules
per_origin_per_hour = 30
total_per_hour = 60
```

An entry in `also_protect` always wins, including over an exact exception. Machine
policy still applies. Automatic attempts share a rolling hour across daemons using the
same Hearth home. Each attempt takes one slot before the tab opens, including failed
reads. Thirty per origin keeps the existing shop allowance, and sixty total bounds
an agent cycling through sites to twice that allowance. A lower configured site cap
still applies. Explicit reads do not spend these slots. Literal path-prefix limits still
apply. Catalog paths select product facts and search cards automatically, and an explicit
request can open other pages on the shop.

The installer asks Chrome for HTTP and HTTPS host access in the unpacked manifest.
First-time users load the printed folder once. A previously connected 1.1.0 or 1.2.0
worker can reload that folder itself. In the macOS fixture Chrome, neither update needed
a permission prompt or a per-site click. If access is withheld in your browser, check
the Hearth extension's **Site access**. Chrome management restrictions still apply.
Run `hearth browser access off` to disconnect the profile, turn off any-site mode and
remove the staged extension files and native host. You can remove the leftover Hearth card
in `chrome://extensions`. To keep using an existing per-site installation, instead set
`[connected_any_site] enabled = false` and run `hearth browser install` to stage its
per-site manifest and retain the saved exact grants.

## Set up a shop

In per-site mode, use the following setup.

1. If the shop is already configured, start at step 2. Otherwise add it to
   `$HEARTH_HOME/config.toml` (normally `~/.hearth/config.toml`).
   For explicit product reads, the first table is sufficient. Include the second table
   for an ordinary scrape to retry after a visitor check, and the third for MCP access.
   Use one product rule per origin. Choose the exact HTTPS origin shown in the catalog below.

   ```toml
   [[connected_shops]]
   origin = "https://www.amazon.com"
   automatic_reads_per_hour = 30

   [connected_check_fallback]
   origins = ["https://www.amazon.com"]

   [connected_browser]
   allow_mcp = true
   ```

2. Run `hearth browser install`. In the intended Chrome profile, open `chrome://extensions`,
   enable **Developer mode**, click **Load unpacked**, and choose the printed folder.
   For an already loaded copy, follow **Upgrade an existing installation** below.
3. Open **Extensions → Hearth connected reader**. If disconnected, click **Connect**. Click **Allow** beside
   one shop or **Allow all configured sites** for every remaining origin shown. The latter
   asks Chrome once for the group. Approve the prompt if Chrome needs new permissions.
   You can close the popup. The worker finishes saving the grants and reports it under **Granted origins** in `hearth browser status`.

For example, `hearth scrape 'https://www.amazon.com/Apple-AirPods-Pro/dp/B0D1XD1ZV3' --browser connected`
requests `https://www.amazon.com/dp/B0D1XD1ZV3`. Dropping variant selectors can change
the version or offer displayed. To switch the shop off, click **Remove** beside it in the
popup, then remove its fallback entries. Keep its path rule in place until you remove the grant.

### Shop catalog

Use `https://` and the exact `www.` host. Each entry selects reviewed data in
[shops.toml](../src/hearth/connected_browser/shops.toml). Configuration accepts an origin
and optional `automatic_reads_per_hour`. A new site's private and public URL namespaces
need review before its grammar can be used with the profile. An unrecognized origin or a
custom pattern in this table fails configuration validation. Upgrade the daemon before
granting catalog sites. Older daemons ignore this table and apply their own grant rules. The older
`[[connected_product_pages]]` table still accepts its original `amazon` and `walmart` layouts.

| Shop host (after `www.`) | Recognized link → query-free document path | Other shop routes refused, for example |
|---|---|---|
| `amazon.com`, `amazon.co.uk`, `amazon.de`, `amazon.ca` | `/[name/]dp/ASIN` or `/gp/product/ASIN` → `/dp/ASIN`. Drops trailing `/ref=tag` and `th` or `psc` equal to 0 or 1. | Orders, addresses, wishlist and cart |
| `walmart.com` | `/ip/[name/]digits` → `/ip/digits`. Drops `classType=VARIANT`. | Lists, pharmacy and cart |
| `target.com` | `/p/[name/]-/A-12345678` → `/p/-/A-12345678` | Registry and cart |
| `bestbuy.com` | `/site/name/SKU.p` drops a matching `skuId=SKU`. `/product/name/J…[/sku/SKU]` → `/product/name/J…`. Both retain the catalog name. | Reviews, questions, mismatched SKU |
| `ebay.com` | `/itm/123456789012` | Search, catalog aggregation under `/p/`, purchase history |
| `etsy.com` | `/listing/digits[/name]` → `/listing/digits` | Market and shop pages |
| `homedepot.com` | `/p/[name/]123456789` → `/p/123456789` | Aisles and lists |
| `costco.com` | `/p/-/name/123456789` or `/name.product.123456789.html` → `/p/-/name/123456789` | Grocery categories and names with escapes |
| `newegg.com` | `/[name/]p/ID` → `/p/ID` for an `N82E` catalog ID or a 3-4-5 marketplace code | Search under `/p/pl` |
| `aliexpress.com`, `aliexpress.us` | `/item/digits.html`. The US origin also drops the observed `gatewayAdapt=glo2usa4itemAdapt`. | Wholesale listings and cross-country redirects |

An explicit connected search lets the shop use the profile’s existing delivery area or
store selection for several items in one read. The following routes apply to
`[[connected_shops]]`. The legacy `[[connected_product_pages]]` rule remains product-only.

| Origin group | Search path | Required search key | Optional paging key |
| --- | --- | --- | --- |
| All four Amazon origins above | `/s` | `k` | `page` |
| Walmart | `/search` | `q` | `page` |
| Target | `/s` | `searchTerm` | — |

For example, `hearth scrape 'https://www.walmart.com/search?q=desk+lamp&page=2' --browser connected`
opens that single results page. The daemon validates the raw link, encodes the term once
and sends the term followed by the optional positive page number. Unknown and duplicate
keys are refused. A redirect or client-side navigation must still identify the same
search. Product visits and automatic attempts cannot navigate into a search. A result
contains up to ten distinct item cards with a canonical product link and any identifiable
price and fulfilment text from that card. The reply reports omitted cards. Reading a
search opens no product links.

A product call (`hearth offers product`, MCP `offers` with kind `product`) can use your
Chrome for a shop's search page too, but only for a shop you opt in separately. A
`[[connected_shops]]` entry alone never lets an automatic read run a search. To opt a shop
in, list it in its own table as well:

```toml
[connected_offers_search]
origins = ["https://www.amazon.com"]
```

This means: product calls may run that shop's search **as you, signed in**, up to the shop's
`automatic_reads_per_hour` in a rolling hour, and every such query appears in that account's
search history and can shape its recommendations. Only shops with a search route above
qualify (Walmart, Target, the Amazon origins). Hearth reads that search page once in a call
when the public reader was refused, blocked or timed out on it (for Amazon always, because
its search answers the public reader with 503 and is never asked), stays on that one search
page, and follows every rule here (grant, protected sites, the withheld name, address and
ZIP, no clicks, no typing). It may read one product page of that shop the same way when a
row needs it to settle an asked colour or storage size. A call over MCP also needs
`[connected_browser] allow_mcp = true`, as for any automatic read. Those rows say "through
the owner's browser", and the first line says when the hourly allowance is used up. A shop
in `[[connected_shops]]` without this opt-in stays on the public reader, and when its search
page refuses, the first line says once that it can be read through your browser once set up
for product-call searches. Remove the origin from the list to stop. The list is its own
table, not a key of the `[[connected_shops]]` entry, so a Hearth process started before
this option existed can still load your configuration.

The daemon matches the raw path before normalization. The whole path must match. Escapes,
dot segments, matrix parameters, fragments, duplicate selectors and unlisted query keys
fail admission. Each top-level redirect and final document must pass the same rule on
the **original origin**, even when both country sites are granted. The public AliExpress
probe redirected from `.com` to `.us`. In that region use the final US item link with
its own grant. Product pages can still load ordinary subresources with the session.

Public probes on November 20, 2026 returned product content for Target, the three Amazon
country sites and the US destination of an AliExpress item. The Home Depot hammer links
returned empty HTTP 200 readings. Best Buy returned an HTTP/2 error, eBay and Etsy
returned 403, Costco returned 429 and Newegg timed out or returned 403. Their shop
links appeared in search results. Disposable fixtures exercise the connected reader
with those URL shapes and synthetic product markup. Best Buy and Costco retain a product name where the probes did not
establish a working shorter link.

The connected result starts with the identifiable product and offer fields. A price
the reader cannot identify is reported in the opening facts. The product parser can
read Product/Offer JSON-LD and microdata. The body is extracted from the redacted
document, and form fields and unrelated script contents stay out of the reply.
On supported shop layouts the facts include the item's delivery and pickup wording,
and its rating and count. Separate membership or shipping
options retain their qualifiers. A short buy-box promise such as “Tomorrow” stands alone
even when a nearby recommendation shows a cutoff. The account holder's name, e-mail,
saved delivery address or ZIP, saved store, card label and member number are withheld
before the page is read, and counted as `connected_browser_identity_omitted:N`; a delivery
promise says `[the account's saved delivery location is withheld]` where its address was.
On a shop's product, listing or search page a store a pickup or stock line names is the one
the shop chose for the account: it becomes `[the reader's own store is withheld]` and the
words around it stay ("Pickup at [the reader's own store is withheld]", "Only 2 left at
..."), counted in the same warning. The public reader applies the same rule to the store and
ZIP a shop picks from the network address (DESIGN.md section 5, The reader's own place).
Hearth never supplies a location as a request parameter. Connected replies bypass
the cache.

A product rule grants no automatic reads by itself. The existing fallback lists and
hourly allowance apply independently. By default the connection lapses after
`[connected_session] idle_minutes` without an explicit connected read: 15 by default, up
to 1440. Automatic attempts do not renew it. With the default an automatic fallback works
for a quarter of an hour after connecting. A longer limit, for example
`idle_minutes = 480`, means that for that long after you click **Connect**, while Chrome
runs, agents can read the listed sites as you, within the path rule and the hourly
allowance. Grants survive restarts. To connect automatically at the next Chrome startup,
select **Connect when Chrome starts** in that profile, or set the following in
`$HEARTH_HOME/config.toml` for the installation. Either choice also applies after a
manual extension reload. Both default to off.

```toml
[connected_startup]
enabled = true
```

If Chrome starts first, one opted-in native host waits for the installation's socket.
It checks at intervals up to 15 seconds. The next use of Hearth starts the daemon.
With keepalive off, the extension makes at most five startup attempts once the socket appears.
**Disconnect** in the popup cancels the wait. An already connected profile resumes after a Hearth
restart while its idle deadline is still in the future. Resuming keeps that deadline.
With keepalive off, click **Connect** after idle expiry.

Set `[connected_keepalive] enabled = true` to keep a startup-opted-in profile connected
whenever Chrome runs with Hearth loaded. Agents on this machine can then read the listed
and granted sites as you at any time. Exact grants, path rules, the product and search
catalog, and hourly caps on automatic reads still apply. The extension skips idle expiry
and reconnects after a restart, sleep or update. **Disconnect** pauses this until you
click **Connect** or start Chrome again. Removing a site grant stops access to that site
immediately. Keepalive defaults to off.

A disconnected extension checks the option through its native host so it can notice a
later config edit. Failed checks back off to one every 12 minutes. While an opted-in
host waits for the daemon, Chrome reuses that single waiting process. An owner pause
stops these checks.

## What you will see

Real shop pages can hold the background tab for seconds. An explicit Amazon
product read on November 20, 2026 took **11.0 seconds** from request to result and
returned 8,745 words. That measurement includes extraction after the tab closed.

In a disposable Chrome for Testing 148.0.7778.96 profile on macOS, a synthetic shop
with about 20,000 DOM nodes, a hanging image, a beacon every 300 ms and layout changes every 400 ms held
the tab for **8.2 seconds before this change and 1.2 seconds afterward** (medians).
The full read took **8.8 and 1.7 seconds**, respectively. All 10,000 detail paragraphs
arrived. For such an Amazon page, **3.5–4.5 seconds is an estimate**. It assumes
the text stabilizes early enough to save most of the old eight-second wait and the
remaining work takes as long as before.

Hearth opens its tab inactive. In an earlier ten-read focus check, Chrome reported zero
window focus changes and the fixture app stayed in the background in all 245 samples.

Chrome can show **“Hearth connected reader” started debugging this browser**, with a
Cancel button. We measured two disposable windows against the same local fixture.

- In the Chrome 159 background window, Chrome created the banner within 38 ms of the
  tab opening. Its native UI marked the banner invisible in every sample, the active
  page kept its height, and Chrome removed the banner 4.95–5.03 seconds after tab closure.
- In a Chrome for Testing 148.0.7778.96 window that was already frontmost before the
  read, the banner became visible within 72 ms. It reduced the page height by 56 pixels
  and disappeared 5.10–5.17 seconds after tab closure. The selected tab, window focus
  and app activation stayed the same.

The site receives each visit as you. A shop can record it in your account's browsing
history, update recommendations, or mark something as read. Hearth allows one connected
read at a time. With keepalive off, the connection lapses after the idle limit (15 minutes by default,
`[connected_session] idle_minutes`). Only an explicit connected read renews that timer. To stop now, click **Disconnect** in the extension or run
`hearth browser disconnect`. To remove the connection permanently, run
`hearth browser uninstall` and remove the extension from Chrome.

## Automatic fallback for a signed-in application

After installing the extension, add the application origin to your Hearth configuration
and grant that same origin in the extension. For example:

```toml
[connected_browser]
login_fallback_origins = ["https://docs.example.com"]
allow_mcp = true  # needed only for MCP
```

With the profile connected, use ordinary `hearth scrape URL` or MCP `scrape(url=...)`.
The public reader runs first. A freshly rendered HTTP 401 with a sign-in title or
password field, or an HTTP 200 login page with a password field, permits one read of the original
URL with the granted session. An HTTP 200 email-code login also qualifies when it has a
recognized English sign-in title and a visible same-origin POST form containing an email
field and a submit button such as “Request Code”. Hearth opens the requested page using the existing session.
The form stays untouched. By default a caller may open any path on a listed application
using your session. To narrow this, configure a path limit below. Origin entries include
the scheme and non-default port, with no path, wildcard, or trailing slash. The default
list is empty.

Fallback document navigations stay on the original origin, even if you granted another
origin. Rate limits, host policy and `retry_on_block=false` stop automatic reads. The
connected attempt shares the ordinary scrape's deadline. Successful reads carry the
`connected_browser` tier and `connected_login_fallback` warning. If the session is
unavailable or expired the original login result is returned. A rate limit received
during the connected read is returned to the caller. Automatic reads do not renew the
profile's idle timer. An unavailable connection, a failed page read or less than three
seconds remaining adds the `connected_login_fallback_unavailable` warning to the public
result. A configured hourly ceiling has its own warning. HTTP
authentication prompts such as Basic or Negotiate are excluded.

Use `--browser public` or MCP `browser="public"` to force a public-only read. Use
`--browser connected` for an explicitly requested private intranet page when the public
reader cannot reach its address, or when a login uses an external identity provider.
In per-site mode, bulk operations, outline and search use the public reader.

## Automatic read after a visitor check

This section describes the per-site mode. In any-site mode the lists below are not
needed: every unprotected origin qualifies, and so do a plain HTTP 403, a bare HTTP 503
and a vendor's check served with status 429 (a response with rate headers is a rate
limit and never qualifies). The mode's hourly limits apply ([Read any site in your profile](#read-any-site-in-your-profile)).

The public reader is a separate hidden Chrome with an empty profile. A shop can show it
a check ("Press the button to proceed", a Cloudflare or DataDome challenge) that your
own Chrome, which carries the shop's cookies, is often not shown. For a site you list,
Hearth then reads the same page once through your connected profile. List the shop
together with a path limit, so only its product pages can be opened with your session:

```toml
[connected_check_fallback]
origins = ["https://shop.example.com"]

[connected_browser]
allow_mcp = true  # needed only for MCP

[[connected_read_limits]]
origin = "https://shop.example.com"
path_prefixes = ["/products"]
automatic_reads_per_hour = 30
```

Grant the same origin in the extension and click **Connect**. The list is separate from
`login_fallback_origins`: an origin listed there does not qualify here, and the reverse.
The default list is empty. Each listed origin also needs a matching
`[[connected_read_limits]]`, `[[connected_product_pages]]` or `[[connected_shops]]` entry. Without one,
the visitor check stays public. The reply and `hearth browser status` name the missing
configuration. To allow every path, including account and order pages, add a
`[[connected_read_limits]]` entry without `path_prefixes`. Its hourly ceiling applies.

The read qualifies when an ordinary `hearth scrape URL` or MCP `scrape(url=...)` (MCP
also needs `allow_mcp`) ends `blocked` by a check a person can pass: the kinds
`cloudflare_challenge`, `datadome`, `perimeterx` and `waf_generic`. A slider or puzzle
(`verification_widget`) offers only the human unlock step. A rate limit, a bare HTTP 403, an
Akamai refusal, a consent dialog, a login page and a missing page do not qualify. The requested URL and the check
page must be on the listed origin, and the URL must pass the entry's path limit (no
query string or fragment on a path-limited site). Screenshots, `wait_for` and
`first_page` keep the public result. A host rule with `deny`, `connected_browser = false`,
`retry_on_block = false` or an egress pin keeps the page on the public reader.

After a qualifying check the routes run in this order, each only if the one before did
not answer:

1. The public reader's own read.
2. The read through your connected profile, when the site is listed, the profile is
   connected and the site is granted. You listed the site because the public readers fail
   on it, and on the first real shop measured (Amazon, 2026-11-20) trying browser recovery
   first cost about seven seconds of every read and never got through.
3. Browser recovery, on by default (`[browser_recovery] enabled = false` turns it off),
   when your profile did not answer: not connected, not granted, the hourly ceiling, or a
   check shown to your Chrome too.
4. An open or archived copy (`[recovery]`).
5. Paid recovery (`[fallback.firecrawl]`, off by default).

A successful read carries the `connected_browser` tier and the `connected_check_fallback`
warning, and is never cached. If only the public reader met a check, the cached public
block (`ttl_blocked_s`, ten minutes by default) lets another scrape of the same URL go
straight to your profile. The read gets at least 12 seconds even when
the public read used up the deadline; an explicit `timeout_s` still caps it. If your
Chrome still shows the check after the wait, or shows a sign-in page, the public result is returned with
`connected_check_fallback_met_check` or `connected_check_fallback_met_login` and a next
step: pass the check, or sign in, in your Chrome and retry once. A rate limit met in your
Chrome is returned to the caller. If no profile is connected, the connection lapsed or
the site is not granted, the public result carries `connected_check_fallback_unavailable`
and its next step, after the `hearth unlock` hint where one is offered, gives the setup step for this installation. It names install and **Load unpacked**
when the bridge is missing, **Connect** when disconnected, and the exact grant when
connected to a profile without that site. A failed read or less than three seconds left adds the same
warning without that line. Nothing on the page is clicked or submitted.

Each read visits the shop as you, signed in, and can hold an inactive tab for seconds.
Chrome can display its debugger banner. See [What you will see](#what-you-will-see).
The shop can record the visit in your account's browsing history and recommendations.
With a limits entry, each attempt counts against the origin's `automatic_reads_per_hour`, the same
count the login fallback uses, so one ceiling covers both. At the ceiling the public
result carries the hourly limit warning and a next-step line. Automatic reads do not
renew the connection's idle timer.

To switch it off, remove the origin from `[connected_check_fallback] origins`. Setting
`automatic_reads_per_hour = 0` stops every automatic read of that origin, after a login
wall too. `hearth browser disconnect` or Disconnect in the extension stops all reads
until you connect again or restart opted-in Chrome. `--browser public` or MCP `browser="public"` keeps one call
public.

## Limit a connected site to product pages

For a shop that also hosts your orders and account settings, restrict the connected
grant to product paths. Add one entry per exact origin to `config.toml`.

```toml
[[connected_read_limits]]
origin = "https://shop.example.com"
path_prefixes = ["/products"]
automatic_reads_per_hour = 30
```

The entry limits an existing grant. The extension still needs that exact site grant
and a connected profile. Automatic reads also require the origin in
`login_fallback_origins` (after a login wall) or `[connected_check_fallback] origins`
(after a visitor check). Without either, a public visitor check continues through the
ordinary recovery ladder. If a recognized visitor check persists in a connected tab,
Hearth returns `blocked` with empty Markdown.

With this entry, both explicit and automatic connected reads may open `/products` and
`/products/123`. Hearth refuses `/products-old`, `/orders` and `/account`. It checks
the requested URL before opening a tab, redirects before sending the next document
request, and the final URL before releasing the capture. A read started on a
path-limited site must stay on that origin. Path-limited URLs accept literal ASCII path
segments (letters, digits, dots, hyphens, underscores and tildes). Routes containing
percent escapes, repeated slashes, query strings or fragments are refused. Omitting
`path_prefixes` allows every path on that origin, including account and orders pages.
The limit covers top-level documents. Product-page JavaScript can still fetch and
display account-specific data as part of that product page.

Each listed origin gets 30 automatic attempts per rolling hour by default, shared by
reads after a login wall and after a visitor check. An attempt counts even if the page
fails. At the ceiling the public login or check result carries an hourly limit warning.
Zero disables automatic attempts for that origin. Explicit reads remain
subject to the path limit and host pacing and do not consume this allowance. A local
database stores an origin digest and attempt time, so reconnecting or restarting Hearth
preserves the count. An empty limits list is the installation default.

## Setup

Use `hearth browser access on` for any-site mode. For per-site grants, follow these steps.

1. Run `hearth browser install`. On macOS and Linux it finds standard Google Chrome,
   Chrome for Testing and Chromium data directories. If it finds several or none,
   it stops before installing. Open `chrome://version` in the intended browser and pass
   the parent of **Profile Path** with `--chrome-user-data-dir`. The option works
   with either `hearth browser access on` or `hearth browser install`. A repeat install
   reuses the previously registered browser. If you just installed Chrome, open it once
   to create the profile.
   This stages the extension under Hearth's home, registers its native host, and starts
   this installation's daemon. It does not load an extension or select a browser profile.
2. Open `chrome://extensions`, enable Developer mode, choose **Load unpacked**, and select
   the extension directory printed by the command. Managed installations may prohibit
   unpacked extensions or debugger access; Hearth does not override those settings.
3. In per-site mode, open **Extensions → Hearth connected reader** and click **Connect** if disconnected, then **Allow** beside
   a configured site or **Allow all configured sites** for the listed group. For another site, enter its origin and click **Add site**. You can
   add a site before connecting. Approve Chrome's request if prompted. The grant covers
   only that scheme, hostname and port.
4. Run `hearth scrape 'https://docs.example.com/page' --browser connected`.

Only one profile and one read can be connected to a daemon at a time. Use
`hearth browser status` to inspect the connection, or `hearth browser disconnect` to stop
it. Status shows the local bridge installation, whether the extension is connected, its
idle deadline or keepalive state, current grants, both automatic fallback lists, the path rule and the
reads remaining in the rolling hour. While disconnected, the extension popup is the
source for its saved grants. Staged files alone cannot establish whether Chrome has
loaded the extension. Polling does not extend the connection.
If Hearth restarts, the extension reconnects automatically within the existing idle
limit, or at any time with keepalive. During a keepalive reconnect, one native host
waits for a listener even if the stopped daemon left its socket file behind. No tab
opens for a reconnect. An interrupted read fails, its tab closes and the
caller can request the page again. During an outage, **Disconnect** in the popup cancels
the pending reconnect. If Hearth is stopped, `hearth browser status` starts it. After
idle expiry with keepalive off, click **Connect**. A startup opt-in starts a fresh
connection when Chrome starts. An owner pause takes precedence over a keepalive reload.

**Upgrade an existing installation.** Run `hearth browser install`. For a copy loaded
before self-update support, **restart Chrome, or click the reload arrow** on the Hearth
card in `chrome://extensions`. Do this once. For the restart option, quit Chrome fully
and reopen it. With `[connected_startup] enabled = true` or the profile checkbox selected,
either action also connects. Otherwise click **Connect** once to start the session.

A disconnected 1.1.0 extension cannot learn about keepalive until it talks to Hearth.
After installing the update, click **Connect** once or fully restart Chrome once with
startup enabled. Check `hearth browser status` for **Kept connected**.

On later installs, a connected profile picks up a changed build without clicks. Hearth
publishes its identity after staging all files. The daemon checks on native command
polls (up to 15 seconds while idle), waits for the complete read including extraction,
and reserves the connection for reload. Chrome reloads the extension and its manifest.
The new worker resumes with the same exact grants and connection settings. Reinstalling identical
assets leaves the worker running. If a reload leaves a different build running, the
popup and `hearth browser status` show the mismatch. Hearth tries once for that build.
If Chrome disables the extension, use the CLI status and the errors on its Chrome card.

If an older popup lost a grant, click **Allow** once beside that site (or enter its origin
and click **Add site**). Chrome can reuse its existing permission. Only the person can
confirm which exact origin that broader permission was intended for.

`hearth browser uninstall` removes the
native host and staged assets; remove the extension in Chrome too.

In a local test with django-allauth 65.22.1 on Django 5.2.19, a signed-out read
redirected to the stock email-code page. Before this change, both normal CLI and MCP
reads returned the login wall. Afterward, both returned the protected note via the
granted session. The two reads sent zero form submissions or emails. [Stock login form](https://github.com/pennersr/django-allauth/blob/65.22.1/allauth/templates/account/request_login_code.html)

Setup currently supports macOS and Linux. The real-browser integration fixture has been
run on macOS with Chrome for Testing 156; Linux has not been live-verified.

## Chrome Web Store distribution

A Store listing would replace Developer mode and **Load unpacked** with **Add to Chrome**.
It would still require a local Hearth installation, a running daemon and the access mode selected by the user. Chrome looks for a native-host executable and manifest on the
computer. The manifest must name each allowed extension ID explicitly.
[Chrome native messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging)

Hearth currently generates a different host name for each installation and writes it
to the extension's `binding.json`. One downloadable ZIP cannot carry that per-machine
file. Before submission, Hearth would need a common native-host name and a way for the
local installer to bind that name to the intended Hearth installation. The host manifest
and relay currently accept only extension ID `lohdnmdblhefccmhplgieblkhpcegohe`.
Compare the dashboard's item ID with it and align the manifest, relay check and
development key before release. A different ID is a separate extension with its own
grants. [Chrome extension identity](https://developer.chrome.com/docs/extensions/reference/manifest/key)

Publishing requires a registered developer account, the one-time fee, a ZIP, a listing,
privacy disclosures and submission for review. Give reviewers a disposable local test
case and explain why the worker needs `debugger` for document navigation and DOM
capture in its own tab. Chrome warns that the permission can read and change data on
all websites. The popup's per-site restriction is enforced by Hearth. Broad permissions
can lengthen review, and approval is the Store's decision.
[Registration](https://developer.chrome.com/docs/webstore/register) ·
[Submission](https://developer.chrome.com/docs/webstore/publish) ·
[Privacy and permission justifications](https://developer.chrome.com/docs/webstore/cws-dashboard-privacy) ·
[Permission warnings](https://developer.chrome.com/docs/extensions/reference/permissions-list) ·
[Review process](https://developer.chrome.com/docs/webstore/review-process)

Each extension update would require a higher manifest version, a new ZIP and review.
Chrome checks for updates at startup and periodically, and installs them when the
extension is idle. The local native host would still update with Hearth, so releases
would need to work with extension and host versions arriving in either order.
[Store updates](https://developer.chrome.com/docs/webstore/update) ·
[Chrome update lifecycle](https://developer.chrome.com/docs/extensions/develop/concepts/extensions-update-lifecycle)

## What the read can do

- Uses the browser's existing session; Hearth neither reads cookies nor copies them to
  its daemon, files, another browser, or an external provider.
- Runs JavaScript, ordinary fetches and page dependencies. It gives the owned tab DOM
  visible/focused semantics so animation frames and intersection-based rendering work,
  while keeping the actual Chrome tab inactive. Chrome displays its debugger banner;
  the person can cancel it.
- Applies the selected mode’s grants or protected rules, host deny rules, `connected_browser=false`, pacing and cooldowns
  before each document navigation, including redirects. URL queries and SPA fragments
  are preserved. Egress-pinned hosts are refused because the extension cannot enforce
  Hearth's transport pins on an existing browser.
- Returns ordinary Markdown with wall detection, code, headings, tables and output
  budgets. Captures and extracted documents are not cached. Explicit `save_to`/`-o`
  still writes the requested result to the caller's chosen permitted destination.
- Closes only the tab it created on success, refusal, timeout, disconnect or cancellation.
  A same-browser-session journal cleans up a leftover owned tab after a worker restart.

## Deliberate limits

Grants and Hearth policy govern **documents opened and captured**, not every resource a
page loads. Dependencies execute with normal browser access, including requests to other
origins. Browser DNS, VPN and network settings apply; this path does not use the public
reader's DNS/private-address guard. Grant only sites you want to run in this profile.
`retry_on_block=false` also vetoes both automatic fallbacks. Explicit connected reads
remain available under a separate host permission. The paid provider uses `fallback=false`. Set
`connected_browser=false` or `deny=true` to prohibit this reader for a host.

The tab's added CSP allows scripts and same-origin behavior but prevents popups, downloads,
form submissions, frames and embedded objects. Service-worker interception of the document
is bypassed so a synthesized response cannot skip this CSP. Offline or service-worker-only
applications, embedded document content, PDFs/downloads, screenshots and `wait_for` are
unsupported in this first version. Very deeply nested DOMs and Unicode hostnames with
ambiguous policy/browser IDNA identity are refused. Inputs, textareas, selections,
editable regions and token metadata are removed before extraction, with an omission
warning. Static text inside forms remains readable. Ordinary article text may still
be sensitive. Links and image URLs may contain access tokens. Editors without
`contenteditable` (including some Monaco/CodeMirror views) are not recognized as drafts.
After DOM readiness, the extension compares rendered text in debugger snapshots taken at
least half a second apart. A loading shell or a pending data request gets two seconds
to produce content. Images, fonts, media, pings, event streams and layout-only changes
can continue during capture. Changing text gets up to 4.5 seconds, subject to the caller's
deadline. Text that still changes at the cutoff or a recognized data request still in
progress carries `connected_browser_incomplete`. If the detector recognizes a visitor
check, the tab stays open within the overall capture budget. A new main-frame document
goes through the same admission and settle checks. The page initiates any navigation.
A later timer can still add text after a populated page has appeared stable.

If the page contains a frame, the result carries `connected_browser_frames_omitted`.
The extension identifies the main document by Chrome's frame ID, even when a child
written by the page has the same URL. It builds a fresh string table from the main
document's nodes, attributes and styles before sending a capture. It drops child
documents and inline frame contents such as `srcdoc` and `data:` sources. The frame
element's class, ID and HTTP(S) source in the parent can still identify a visitor check.

If Chrome's snapshot lacks a unique match for the main frame ID, the extension sends
only the failure `frame_isolation_failed`. Attachments and non-HTML top-level responses
still return `unsupported_document`. An older daemon receives its existing
`capture_failed` reason for the frame refusal. Until it reloads the staged update,
an older worker still refuses a child with its parent's URL and sends Chrome's shared
string table on accepted reads. The reload happens between reads and uses the existing
permissions and site grants.

A local Django 5.2.19 admin installation provided a second application check. A fresh
SQLite database contained one test group. Anonymous access to the groups list
redirected to Django's HTTP 200 login form. Using a disposable staff session and the
stock Django admin templates, the ordinary CLI and MCP both returned the named group.
The group text did not appear in Hearth's runtime files. External account coverage
remains unverified.

## Evidence and source reuse

`tests/browser/test_connected_frames.py` checks the native message for frame-only
text before extraction. Its fixtures embed a parent-written frame, inline `srcdoc`,
blob and data URLs, and a cross-origin frame that must receive no request.

Run `uv run pytest -q -m browser tests/browser/test_connected_read.py`. It uses the actual
CLI, MCP tool, daemon, native host and production extension in a new disposable profile:
the public read reaches a login wall, then the connected read recovers an authenticated
article rendered through animation frames, IntersectionObserver and fetch. Assertions
check an exact passage, code, a table, form-value exclusion, blocked cross-origin redirect,
timeout cleanup, grant removal and extension-worker restart cleanup. Expanded cases
cover strict cookies, an expired session, inputs and editable drafts, static form text,
blocked automatic form submission and popups, omitted frames, unfinished image loads,
and uncached repeat reads. The native protocol rejects stale extensions with an update
message before opening a daemon connection. Unit tests also prove MCP is disabled by
default and that connected reads do not call the public engine or cache.

`uv run pytest -q -m browser tests/browser/test_connected_check.py` covers the read after
a visitor check with the same real pieces. The public reader meets a one-button check on
a local shop page; the fixture profile holds the shop's cookie and receives the product.
It checks the CLI and MCP reads, the listed site before connecting and the retry after,
a page where the profile also gets the check, a path outside the limit (the fixture
server receives no request carrying the cookie) and the hourly ceiling. A successful Amazon US read was also reported. The expanded catalog was
exercised with synthetic connected captures and a disposable fixture profile.

MCP's opt-in is a client feature switch, not a boundary against a local agent that can
run the CLI. The CLI can read already-granted origins. Even a top-level GET may change
account state (for example logout or mark-as-read). Choose grants accordingly. Every
output `offset` re-reads the live page; use `save_to`/`-o` for a stable long-document copy.
HTTP 429 or any Retry-After, including on a redirect, stops before the next document
request and records the cooldown.

These tests establish the synthetic mechanism. Real applications may depend on blocked
frames or service workers, and JavaScript can still issue requests with side effects
(for example marking a notification read). Branded Chrome setup and Linux installation
have not been exercised end to end. No personal browser was installed or read.

The extension reuses the owned-tab and fixed-identity design from Microsoft's
[Apache-2.0 Playwright extension](https://github.com/microsoft/playwright/blob/1a8c66d5ab4d38a438a5af196fb85bb2f6cebd26/packages/extension/src/ownedTab.ts).
Its native bridge follows Chrome's documented
[native messaging framing](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging),
also used by the [MIT mcp-chrome project](https://github.com/hangwin/mcp-chrome).
These are architectural/API reuse, not copied vendor modules or new runtime dependencies.
