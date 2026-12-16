# hearth documentation

Start with the [README](../README.md): what hearth does, the [quick start](../README.md#quick-start) and the
[tools](../README.md#tools). The pages here go further.

## Use it

| Page | What it covers |
|---|---|
| [USAGE.md](USAGE.md) | Install, compatibility, every command with examples, and the full story of pages behind a check (`hearth unlock`, passes). |
| [CONFIGURATION.md](CONFIGURATION.md) | Every setting: host policy, tool sets, output files, cache, HTTP first, evidence reads, crawls, search engines, proxies, copies of blocked pages, Firecrawl recovery, the daemon and its logs. |
| [LINUX.md](LINUX.md) | Install on Ubuntu, Debian, Fedora and Arch, what works, containers, and the steps to check it on a machine. |
| [WINDOWS.md](WINDOWS.md) | Install on Windows 11, what works there, and the steps to check it on a machine. |
| [TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Fixes for install and setup, search, blocked pages and the daemon. |
| [CONNECTED_BROWSER.md](CONNECTED_BROWSER.md) | Reading granted sites through your own signed-in Chrome profile. |
| [BROWSER_RECOVERY.md](BROWSER_RECOVERY.md) | The tier, on by default, that retries a detected bot check in a separate browser. |
| [BROWSER_HTTP.md](BROWSER_HTTP.md) | HTTP reading for public HTML and the optional browser-like transport for typed files. |
| [SITE_OPERATORS.md](SITE_OPERATORS.md) | What hearth does and never does when it reads a site, and every access behaviour with its default and switch. |

## How it is built

| Page | What it covers |
|---|---|
| [DESIGN.md](DESIGN.md) | What is in, what is out and why; section 7 lists the access features and the evidence for each. |
| [AGENTS.md](../AGENTS.md) | The code map: which package holds what, and the rules for changing it. |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Setting up, the checks a pull request must pass, and how evals are run. |
| [SECURITY.md](../SECURITY.md) | What hearth guards against, and how to report a vulnerability. |

## How well it works

[BENCHMARKS.md](BENCHMARKS.md) gathers the headline results with their dates and methods. The
pages below are the dated measurements behind them.

| Page | What it covers |
|---|---|
| [evals/README.md](../evals/README.md) | How eval cases are written and scored. |
| [evals/reader-comparison/README.md](../evals/reader-comparison/README.md) | hearth against Firecrawl, wigolo and PageSift on the eval suite (2026-11-17). |
| [evals/reader-comparison/independent-articles.md](../evals/reader-comparison/independent-articles.md) | hearth against Trafilatura and Readability on Scrapinghub's article benchmark. |
| [evals/ranking/README.md](../evals/ranking/README.md) | How search result order is measured and trained. |
| [evals/rivals-2026-11-23.md](evals/rivals-2026-11-23.md) | hearth against Tavily on the two graded panels. |
| [evals/builtin-2026-12-02.md](evals/builtin-2026-12-02.md) | hearth against Claude Code's built-in web tools on two research panels. |
| [evals/browser-recovery-2026-11-17.md](evals/browser-recovery-2026-11-17.md) | Browser recovery on 48 hosts. |
| [evals/browser-recovery-2026-11-20.md](evals/browser-recovery-2026-11-20.md) | Browser recovery on 290 public pages, the comparison behind the default. |
| [evals/recovery-drivers-2026-11-17.md](evals/recovery-drivers-2026-11-17.md) | Recovery browser drivers and delayed inspection. |
| [evals/browser-http-2026-11-17.md](evals/browser-http-2026-11-17.md) | The browser-like HTTP pilot on public PDFs. |
| [evals/public-html-http.md](evals/public-html-http.md) | Identified HTTP for public HTML. |
| [evals/http-refusal-public-copies-2026-11-18.md](evals/http-refusal-public-copies-2026-11-18.md) | Public copies after an HTTP refusal. |
| [evals/availability-2026-11-20.md](evals/availability-2026-11-20.md) | Public availability lookups. |
| [evals/availability-2026-11-23.md](evals/availability-2026-11-23.md) | Dated travel quotes. |
| [evals/availability-round3.md](evals/availability-round3.md) | Travel lookup measurements, round 3. |
| [evals/linux-2026-11-20.md](evals/linux-2026-11-20.md) | Install and reads on Debian 13, arm64 and amd64. |
