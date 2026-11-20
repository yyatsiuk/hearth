# hearth documentation

Start with the [one-command install](../README.md#quick-start) and the [agent connection instructions](../README.md#connect-an-agent). The README also covers what hearth reads, the
tools and how well it works. The pages here go further.

| Page | What it covers |
|---|---|
| [USAGE.md](USAGE.md) | Every command with examples, and the full story of pages behind a check (`hearth unlock`, passes). |
| [CONFIGURATION.md](CONFIGURATION.md) | Every setting: host policy, tool sets, output files, cache, HTTP first, evidence reads, crawls, search engines, proxies, copies of blocked pages, Firecrawl recovery, the daemon and its logs. |
| [DESIGN.md](DESIGN.md) | What is in, what is out and why, with the measurement behind each decision. |
| [BROWSER_RECOVERY.md](BROWSER_RECOVERY.md) | The tier, on by default, that retries a detected bot check in a separate browser. |
| [BROWSER_HTTP.md](BROWSER_HTTP.md) | HTTP reading for public HTML and the optional browser-like transport for typed files. |
| [CONNECTED_BROWSER.md](CONNECTED_BROWSER.md) | Reading granted sites through your own signed-in Chrome profile. |
| [ACCESS_STATUS.md](ACCESS_STATUS.md) | Which access features have shipped, with their evidence and limits. |

Measurements:

| Page | What it covers |
|---|---|
| [evals/README.md](../evals/README.md) | How eval cases are written and scored. |
| [evals/reader-comparison/README.md](../evals/reader-comparison/README.md) | hearth against Firecrawl, wigolo and PageSift on the eval suite (2026-11-17). |
| [evals/reader-comparison/independent-articles.md](../evals/reader-comparison/independent-articles.md) | hearth against Trafilatura and Readability on Scrapinghub's article benchmark. |
| [evals/ranking/README.md](../evals/ranking/README.md) | How search result order is measured and trained. |
| [evals/browser-recovery-2026-11-17.md](evals/browser-recovery-2026-11-17.md) | Browser recovery on 48 hosts. |
| [evals/browser-recovery-2026-11-20.md](evals/browser-recovery-2026-11-20.md) | Browser recovery on 290 public pages, the comparison behind the default. |
| [evals/recovery-drivers-2026-11-17.md](evals/recovery-drivers-2026-11-17.md) | Recovery browser drivers and delayed inspection. |
| [evals/browser-http-2026-11-17.md](evals/browser-http-2026-11-17.md) | The browser-like HTTP pilot on public PDFs. |
| [evals/public-html-http.md](evals/public-html-http.md) | Identified HTTP for public HTML. |
| [evals/http-refusal-public-copies-2026-11-18.md](evals/http-refusal-public-copies-2026-11-18.md) | Public copies after an HTTP refusal. |

Contributing: [CONTRIBUTING.md](../CONTRIBUTING.md) and [AGENTS.md](../AGENTS.md).
Security: [SECURITY.md](../SECURITY.md).
