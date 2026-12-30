# Changelog

All notable changes to hearth are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Changed

- The Chrome Web Store has version 1.7.0 of the extension. Chrome gives it all sites when you add it, and **Only sites I
  choose** in its window limits it. It also reads PDFs and other files through your Chrome.

## 0.1.3 - 2026-12-27

### Added

- The extension can be installed from the [Chrome Web Store](https://chromewebstore.google.com/detail/hearth-connected-reader/mgpffobhheklacjcpcpbbopniofojkmb).
  Then `hearth setup --from-store` sets up hearth and connects it.

### Changed

- Search asks Keenable (keenable.ai) first, and the other engines when its answer does not serve. Your searches now go
  to it; `disabled_engines = ["keenable"]` sends it nothing. [Engines](docs/CONFIGURATION.md#engines) says what it
  keeps.
- Keenable previews are longer: up to 2,000 characters for the first three results, 400 for the rest.

- A `batch_search` reply holds 18,000 characters unless you ask for more (`max_chars`, `--max-chars`, up to 60,000), so
  programs that cut long replies still show every query. Each query keeps its best results and strongest passage, and one
  line names what was left out.
- Under a search with quoted words, `search` and `batch_search` list the results that show them first. One line divides
  them from the rest, which are listed with a short quote and no page passage. The JSON reply is as before.

### Fixed

- A search leaves out an engine that answered only part of a longer question, such as its first word, when another engine
  answered most of it.
- A search engine that keeps refusing hearth is left alone for a while and named in the reply. DuckDuckGo refuses with an
  empty answer, which used to be reported as "no results" and was asked again with every search.

## 0.1.2 - 2026-12-26

### Added

- `uvx hearth-reader setup` installs hearth and sets it up in one command.
- A Claude Code plugin: `/plugin install hearth --marketplace yyatsiuk/hearth`.
- `hearth browser status` says how many Cloudflare checkboxes were clicked in the last 90 days and after how many the
  page opened. The count stays on this computer.
- A PDF, office document, CSV, JSON, XML or text file is read through your own Chrome too, up to 64 MB, without a
  download and without a copy on disk (`--browser connected`, or on its own where you allowed that).

### Changed

- The first read of a Javadoc, rustdoc, Docutils, Sphinx or Wikimedia page is answered from the HTML the site sends to
  Chrome instead of waiting for the page to render.
- A page whose site refuses hearth is answered from its archived copy sooner: the copy is looked for while the second
  browser still waits for the site's check. The live page is still the answer when that browser gets it.
- A large PDF that a site sends slowly is downloaded over two connections when that is faster.
- Video pages are read faster, and a creator's captions listed with a track id are preferred to automatic ones.
- The Chrome Web Store copy of the extension (1.7.0, not in the store yet) gets all sites in Chrome's install warning, so
  there is nothing left to allow.
- **Site access** in the extension's window is one choice of two: "All sites" or "Only sites I choose". Sites allowed
  earlier are no longer listed under "All sites" as if they were the only ones. Both copies of the extension have it.

### Fixed

- A question that names the page it is asked of, by its title or address ("In the paper 'TITLE', which ..."), gets the
  passage that answers instead of passages that repeat the title.
- A page whose text comes in parts is read after the later parts: hearth no longer counts the seconds it spends reading
  an unfinished page as waiting, and waits up to 4 s for data the page still asks its own site for.
- A page that opens a pop-up while hearth reads it can no longer bring hearth's hidden Chrome in front of your windows.
- Formulas that a page draws with MathJax over hidden MathML, as Wikipedia does, are read.
- Closed sections of older accordions, whose titles name them by `href` or `data-target` without ARIA attributes,
  are read.
- An e-mail address that Cloudflare hides reads as the address over plain HTTP too, not as "[email protected]".
- A name on a button inside a line of text is read with the line: PubMed Central papers name their journal, and a
  list of authors names all of them.
- A question answered beside the main text no longer gets "the text read does not contain" at the top of the reply. A
  labelled value ("**Budget** $25,000,000") is found by its label alone.
- A narrow column of labelled facts beside the text is read with the page instead of being dropped as a menu.

## 0.1.1 - 2026-12-26

### Added

- PubChem record pages and NCBI gene, ClinVar, SNP, nucleotide and protein pages are read from the sites' free data
  services instead of ending at their "Checking your browser" page.
- A page that shows only its frame while its table or text is still loading is waited for and read again.
- A grid with frozen columns is read as one table, with each value beside its row's name.
- The lines of a CodeMirror editor on a page are read as one block of code.
- The address of a public Google Doc, Sheet, Slides deck or Drive file gives the file's content instead of a few words
  from the page; a private file is reported as a login wall.
- EPUB books, OpenDocument files (`.odt`, `.odp`, `.ods`) and old Excel `.xls` files are read instead of answering
  `UNSUPPORTED (binary)`, and a Jupyter notebook is read as its cells instead of raw JSON (`mode=full` keeps the JSON).
- Old Word `.doc` and PowerPoint `.ppt` files and RTF are read, and office files over 5 MiB (up to 64 MiB) are no
  longer refused.
- A Chrome Web Store package of the extension can be built (`python -m hearth.connected_browser.package`), with icons
  and a button that allows all sites. hearth accepts the store copy; it is not in the store yet.
- The extension has a new window: one status and one action, pause and resume, the latest page and how it went, and
  the sites agents may read. It connects when it opens, without a Connect click, and the store copy opens a welcome
  tab after it is installed.
- `hearth setup --from-store` and `hearth browser access on --from-store` set up the Chrome Web Store copy (not in the
  store yet).
- A site an agent asks for and you have not allowed shows in the extension's window with a button that allows it.
- The address of a PNG, JPEG, GIF, WebP or TIFF picture is read instead of refused as binary: `scrape` shows the
  picture (over MCP beside the text, from the command line as a file) with the text recognised in it.
- `screenshots` on a PDF shows the page itself, as an image beside the text over MCP and as a file from the command line, so
  that a stamp or a character OCR got wrong can be checked. A `scrape` reply made from a scan names the page and the call.

### Changed

- A PDF that does not download within the call gives the pages that have arrived, says which they are and that the
  rest had not arrived, and names the next call, which downloads only the rest. Before, such a read ended with
  nothing and the next one started again. The server must support byte ranges.
- PDFs up to 128 MiB are read (before, 50 MiB), and a CSV, TSV or XLSX file over 5 MiB whose address does not name it
  is read as a table when the response names it, where the reply was a size error.
- `hearth setup` asks once for all the agents it finds, with the files it would change; `c` shows each exact entry
  and asks one by one.
- At a terminal, `hearth browser access on` (and a yes in `hearth setup`) opens Chrome, shows the extension folder
  ready to drag, fills the clipboard, prints only the steps left and waits until Chrome has connected. New
  installations keep the extension in a folder named `Hearth extension`.
- The README leads with the 25 December benchmark of Claude Code with and without hearth 0.1.0.

### Fixed

- An index page that is only lists of links is read when a cookie notice is pinned over it. Before, the notice passed
  for the article and the lists were dropped.
- The names in a table column that stays in place while the rest scrolls sideways are read. Before, a league table
  gave the scores without the teams.
- List items that show nothing (icon buttons, closed filters) are no longer written as empty `-` and `- [ ]` lines.
- A comment that a page holds twice, once without the links of its text, is read once.
- A page that shows only the site's name and "loading", in any of 13 languages, is waited for; one that never fills is an error
  (`not_rendered`) instead of a page of six words.
- A page that shows only its title and a few links while its text is still on the way is read again once the text came.
- A page whose text is hidden until its script has checked that it is not inside another page's frame is read over
  plain HTTP too.
- A site's own "Human Verification, please tick the checkbox" page is reported as blocked instead of as content.
- A page whose whole text sits in one box named like a side panel is read, where the reply was empty.
- Answers folded under a question are read when the page does not link the two, and when the fold hides them by
  `visibility` or `opacity`. Before, only the questions were in the reply, without a warning.
- Every column of a board that runs past the screen's edge is read, with column titles that are buttons.
- A page whose site is down (HTTP 500-599) is answered from the Internet Archive's copy when there is one of the last
  two years, labelled as such. Before, hearth looked for a copy only of blocked and missing pages.
- A page that reloads or navigates twice while it is read is now read, where the reply was a network error. A page that
  keeps reloading is reported as that.
- A page that only asks the visitor to prove they are a person, in the site's own words and sent as an ordinary page,
  is reported as `blocked` instead of `ok`.
- A refusal page sent as if it were the page asked for (HTTP 200, "Access Denied" and a reference number) is reported
  as `blocked` instead of `ok`, so hearth looks for a copy or asks your Chrome as after a 403.
- The first read through your Chrome after any-site access is switched on is no longer refused as "not allowed".

## 0.1.0 - 2026-12-25

First version. hearth is alpha: the CLI, the MCP tools and `config.toml` may change in a
minor release ([what stays compatible](docs/USAGE.md#compatibility)).

### Fixed

- A read that runs out of time while a PDF downloads says so: how much arrived and how long the whole file needs, in
  place of "the page showed no text".
- A `query` answered by a PDF table that lost its layout gets the numbers under the table's caption, not only the
  sentence that points to the table.
- A page whose text comes a moment after its cookie window is read with that text instead of being reported as a
  consent wall, and a page that is nothing but a CAPTCHA box to tick is reported as a check, not as a few words of `ok`.
- A `query` that quotes text from a page gets the passage that holds it, also when a function name inside the quotation
  names another section.
- The Internet Archive's copy of a page that is gone or refuses hearth opens in about 3 s where it took about 25: its
  HTML is read over plain HTTP, and Chrome renders the copy only when that holds no readable page. Chrome also asked the
  archive for every stored script and picture and waited for each. Both of the archive's lookups are asked side by side.
- On a Mac, hearth's questions to its Chrome no longer queue behind the messages of the pages it reads.
- A page that is gone or refuses hearth is answered from the Internet Archive's copy more often: when the archive's
  lookup says there is no copy, which it sometimes says of a page the archive holds, or fails, its index is asked too.
- Reference pages that show a function's text only after a click on its name are read with that text: Jazzy, Scaladoc and
  most inherited members in the Android reference lost it. hearth clicks the names in its own Chrome and reads what the page
  then shows, so text that no click brings up stays out. In a signed-in page nothing is clicked, and the reply names such items.
- A long scanned PDF read to its end is recognised by up to three processes at once instead of one, with the same text.
- A page whose list entries are `<button>` cards in its main text is read: a card with a heading and a line, or with three lines
  of text. Filter chips and tabs with a name and a count, buttons that open a menu or panel, and cards inside a menu, a form or an
  article's header are still left out.
- With GitHub's API limit used up (60 requests an hour without a token), an issue page whose plain HTML holds the whole
  thread is read over plain HTTP instead of in Chrome. A thread with comments still to load or a hidden comment is read in Chrome as before.
- One page of a `batch_scrape` that fails unexpectedly, while it is read, written to its file or laid out in the reply,
  no longer fails the whole batch or prints the error's text: its entry says it failed and the other pages come back.
  Text holding half of a surrogate pair failed the whole batch too; that half is now replaced.
- API documentation keeps the names of its functions, their brackets and return types. Pages made with Sphinx (Python, NumPy,
  PyTorch, Django), Javadoc and TypeDoc lost them, because their boxes are named like the signature under a forum post.
- `search` with `deep=true` asks its ten pages over plain HTTP before it starts Chrome, as `evidence` does. It had opened
  nearly every page in Chrome. Several results of one host are asked that way only where plain reads of it have been
  passing. A search with a `time_range` still renders its pages, for their dates.
- Reference pages made with JSDoc, Haddock and Doxygen keep the name, import line and description that stand before their
  members. Links inside a heading, a tag row at the end of a page that scrolls inside a box, and the platform versions under the
  title of Apple's documentation stay too.
- Reference pages keep an entry named after a website part, such as `follow`, `share`, `footer`, `menu` or `set_cookie`,
  when it shows its signature (`share(depth)`): its id no longer makes hearth take it for a share row or a menu. They
  also keep a list of a few links between two sentences, the second of two operations with the same summary, and text
  above a code block whose class happens to say "copy".
- On a Mac, `hearth setup` and every start of the background service have Apple's text recognition model prepared
  ahead, without waiting for it: macOS compiles it for 30-50 s after an install, a macOS update or a cleanup on a
  full disk, which the first scanned PDF had to wait out. A scan that times out says the Mac may be preparing it.
- A site asked without `www.` that answers under `www.`, or the other way round, can earn plain HTTP reads, and a page of it
  that Chrome cannot finish in time can be answered with its plain reading. Such an address counted as another site.
- A table that names its columns no longer disappears from an article when each row starts with a link to another page of the
  site: such rows looked like a list of other stories. Lists of stories beside the table are still left out.
- After hearth starts, a Chrome that connects by itself is back within about 2 seconds instead of up to 15. A page refused
  before that waits for it, at most until 10 s after the start, instead of being answered as if Chrome were not connected.
- Whole sections no longer go missing from the middle of an article that fades its blocks in as they come into view: text the
  scroll pass outran is brought into view again and read if the page shows it. Text a page keeps invisible stays out.
- A page a script draws, whose text came just after hearth had stopped reading, is no longer returned as empty: when a reading
  holds no text and the page still has a request of its own open, the page stays open until its text is there (at most
  4 s more, or 8 s while it is replacing itself) and is read again without loading it a second time.
- A `scrape` with a `query` that names a page of a PDF shows that page whole, up to 8,000 characters. Beside a page that is
  short together with the text outside its main part (12,000 characters in all), that text is shown whole too, not only
  the lines that share the question's words.
- A `scrape` with a `query` and no size set also shows how the page begins: a page of up to 12,000 characters is
  shown whole, and a longer one opens with its first lines under `Start of the page` before the passages.
- A page whose content is held back behind a robot-check window, laid over it in the browser while the site answers
  HTTP 200, is reported as blocked and read a second time; its menu and footer were returned as the page. A page
  that is readable under such a window is returned as before.
- `hearth setup` offers to connect your agents whenever pages can be read; a failed search check held that back before.
- A `scrape` with a `query` also searches the text a page shows outside its main text, such as a byline, a side column
  or a footer. Up to four matching lines follow the passages under `Outside the main text`. A value on the line under
  a label the question names ("Color:", then "Navy") is shown with its label.
- The first reply to a question about a data file holds more of what was asked: a year or month selects the rows dated in it
  and `2023` finds `2023.0`, a sheet named in the question is searched alone, matched rows come with their values, and every
  asked column is shown when it fits. What was chosen or left out is said.
- A page read with a query shows a financial statement named by its title whole, never one year of three, and shows the rows
  of a PDF table whose title or note matched.
- A query that names a page of a scanned PDF is answered from that page and its neighbours, recognised first, instead
  of waiting for the whole file. Recognised pages are kept for a week, so a later call on the same file goes on from
  there; `hearth cache clear` removes them. Those of a file marked `no-store` or read with your own sign-in are not kept.
- On a Mac, a call that ends while Chrome is still starting no longer leaves that Chrome running on its own.
- A page that does not exist (404 or 410) no longer holds up the other pages of an `evidence` or `batch_scrape` call
  while an archived copy is looked for; the reply says that `scrape` of its address looks for one.
- A page its site refuses no longer holds up an `evidence` reply that has read another page, while a copy of the
  refused one is looked for; `scrape` of its address still looks for one.
- The daemon no longer keeps what each `evidence` call worked out after the call has ended.
- An `evidence` call reads its pages before its slowest search engine has answered: likely pages are asked for early,
  and three engines' answers settle the first ones. `[evidence_early] ahead = 0` and `settled = 0` turn it off.
- An `evidence` reply keeps a name or number that a page's search excerpt held and its chosen passages left out:
  the page's own sentence follows them as `Also on this page:`, in spare room only.
- A page or README with some twenty-five quotes inside each other, as a long mail thread has, no longer holds up
  the daemon: the time a line took doubled with every quote.
- A page whose place data gives the place itself as its address (an `@id` that refers back) is read; the read failed with an error before.
- MCP tools say whether they only read, so an agent runs the reads of one message side by side instead of one after another. `scrape` and `batch_scrape` no longer take `save_to` or `out_dir` over MCP: the new `save` tool writes files, and an old call is refused with the `save(...)` call to make. The command line is unchanged.
- A connected read follows a page's automatic GET form, as Reddit's visitor check uses, instead
  of returning the empty check page. A POST form is still never sent.
- A page that answers 200 with a `Retry-After` header is read, not reported as rate limited,
  and a redirect whose `Retry-After` asks for no wait is followed. Reddit sends
  `retry-after: 0` on every page and redirect, so every Reddit read was refused.
- A 200, 202 or 204 is never a rate limit, whatever `Retry-After` or `X-RateLimit-Remaining: 0`
  it carries, in plain HTTP, native HTTP, Chrome and the visitor-check recovery browser; a page
  that passed through a redirect with a wait is no longer reported as rate limited. A redirect
  with `Retry-After` is followed after its wait, and a pause is never longer than an hour.
- A 204, or a 202 with no body, is an empty successful read, not `empty_body`. A 503 that names a
  wait says "service unavailable", and a `Retry-After` of 0 on a 429 cools an endpoint for a second,
  not ten minutes. A failure kind comes from the error itself, not from words in the address.
  Car, home and job reads say "wait, then read again" on a 429, and name the proxy settings on a 407.
- A page that is only a proof-of-work check (Anubis, Cerberus) or another holding page is
  reported as blocked, not as an ordinary read. A proof-of-work check that clears by itself is
  waited for, as a person's browser would. A page whose only words say it needs JavaScript or a
  supported browser is an error, and a redirect to a site's region-refusal page is blocked.
- Date filters keep a page when its publication and revision dates disagree about the window.
- DuckDuckGo Web receives the language indicated by a query’s letters. An empty general search engine suggests setting `lang` when the query’s letters identify a language.
- Reads name the other tabs whose content was unavailable and include addresses supplied by
  their controls.
- Full and main reads share article datelines with evidence and search. Replies keep
  publication dates on attributed copies. Search excludes those copies when checking dates.
- Date-filtered search results distinguish a page read without a usable date, a page left
  unread within the search limits, and a failed read. The warning counts the shown rows in each group and the pages dropped.
- Page dates recognize list markers and emphasis before existing date labels and preserve
  the stated precision of a year followed by a month name and optional day.
- A read whose browser tab or session disappears tries once on a fresh tab.
- Single reads keep their reading time while waiting for a tab or host. The whole read
  ends within 120 seconds of receipt or the caller’s shorter timeout.
- `hearth doctor` now warns when the search container still uses older settings after an upgrade.
- `hearth setup` installs its own search on Python 3.15 too, the version uv fetches on a machine without Python.
- Open MCP sessions keep their client code and packaged tool declarations through an
  in-place update. If the client could only partly load, its next call after an update
  reports that the server is stopping. Hearth flushes outstanding replies and exits.
  Call again on hosts that restart Hearth, or reconnect or start a new session. With
  an incompatible SDK stdin helper, Hearth keeps serving the reconnect message.

- Search puts pages showing all quoted phrases first and warns when none of the returned listings contains them all.
- Long PDFs: each passage from a PDF names its page (`[page N]`) and a complete search says it searched all pages, with the page and `first_page` to continue when it stopped early. The skipped-word markers of a passage reply count the same words as the page total, so they add up (table pipes, rules and page comments were counted as words). Fully ruled tables stay tables when justified text leaves wide gaps in a cell; a tall row, or a row boxed alone at the top of a page, stays in its table instead of falling out as running text, and a row that cannot join one says its columns are not aligned.

### Added

- An arXiv paper is read several seconds sooner: its record, its text and its citations are asked for side by side, and the
  record of a pinned version and of the newest one come in one call instead of two that must lie 3 s apart.
- A long PDF with a text layer is read in about a third of the time on a Mac or Linux machine with spare cores:
  files of 40 pages or more that are read whole have their pages laid out by up to four processes. The text is the same.
- A `scrape` with a `query` answers as soon as the passage it would answer with stands on the page, instead of waiting
  until the page has finished loading. The reply says so, and the finished page is cached for the next question.
  `[early_answers] enabled = false` turns it off.
- `uv tool install hearth-reader` installs hearth from PyPI: no Git, no compiler. Python 3.14 and 3.15 work too.
- Web search without Docker on macOS and Linux: `hearth setup` installs SearXNG (130 MB) and hearth starts and stops it
  by itself. An existing search container or `searxng_url` stays in use; [Leave Docker](docs/USAGE.md#leave-docker) says
  how to switch. Windows still needs Docker for search.
- When a site refuses hearth's own browser (HTTP 403 or 418, a visitor check, an almost empty page) and no Chrome of
  yours is connected, the reply says once per site and session that your own Chrome may open it and names the one command,
  `hearth browser access on`. `hearth setup` asks about it once, default no. `hearth browser access off` stops both.
  With Chrome connected in any-site mode, a 418, Akamai's refusal page and an almost empty page are now read through it too.
- `hearth browser access on` uses ordinary Google Chrome when several Chrome builds are installed, and says how to reach
  the hidden folder in the file dialog.
- A page read in Rust, on by default (`[reading] core = "rust"`). Its library is inside
  the packages for macOS, Linux and Windows; an installation from Git reads every page in Python. `core = "python"`
  keeps Python. `hearth stats` counts the pages Rust read and those left to Python.
- A local daemon that owns the browser, the cache and request pacing, behind a CLI and an
  MCP server over stdio. The MCP server lists seven core tools by default; `--tools research`
  and `--tools all` list more.
- `scrape`: reads a URL as Markdown. Pages are rendered in the installed Chrome when a plain
  request is not enough. Long pages are paged, and `query`, `section` and `offset` return only
  the passages, table rows or JSON fields you ask for.
- Readers for PDFs (scanned ones through OCR on macOS and Linux), Word, PowerPoint and Excel files, arXiv
  papers with their math, and video captions and metadata.
- Adapters for the APIs of GitHub, PyPI, npm, Hacker News, Stack Exchange and Hugging Face.
- `search` and `evidence`: web search through a local SearXNG container, and one call that
  searches, reads the first results and returns the passages that bear on a question with
  their sources and dates. `batch_search` runs up to ten searches at once.
- `changes`: releases of a PyPI, npm or GitHub project since a date, with release notes.
- `batch_scrape`, `outline`, `map`, `crawl` and `crawl_status`: several pages at once, a long
  page's outline, URL discovery from sitemaps, and robots-aware site crawls into Markdown
  files.
- A docs library (`library_add`, `library_search`, `library_sync`, `library_list`): documentation
  mirrored as local Markdown files that agents can grep and search.
- `offers`: priced flights, hotels, holiday rentals, rental cars, US cars for sale, homes,
  job postings and store prices behind search pages.
- Honest failures: a detected bot check, login wall, rate limit or empty search is reported as
  that, with what to try next. Host admission, pacing and a private-network guard apply to every
  request.
- `hearth unlock` for passing a site's check in an ordinary Chrome window, and an optional
  connected browser that reads through your own signed-in Chrome, off by default.
  Existing connected-browser installations need the updated extension for resource filtering.
  Run `hearth browser install`. If `hearth browser status` still reports an older extension,
  click **Reload** on its card in `chrome://extensions`.
- `hearth setup`, `hearth doctor`, `hearth reads` and `hearth daemon stop`: install checks and
  agent registration for Claude Code, Codex, Cursor and Claude Desktop, health checks, a
  record of which sites agents read, and daemon control.
- Linux support: Chrome runs in a window on a private screen that nobody sees (with Xvfb),
  scanned PDFs are read with Tesseract, and `unlock`, the connected browser and Claude Desktop
  registration work. hearth uses an installed Google Chrome or Chromium, and says so when the
  system refuses Chrome its sandbox. It was tested on Ubuntu 22.04, 24.04 and 26.04, Debian 12
  and 13, Fedora 43 and Arch, not yet on a real desktop ([hearth on Linux](docs/LINUX.md)).
- Windows 11 support: the reader, the docs library, search through Docker Desktop and agent
  registration. It was tested on Windows Server 2025, not yet on a Windows 11 desktop. `unlock`,
  the connected browser and OCR are not available there ([hearth on Windows](docs/WINDOWS.md)).
- `hearth eval`: an extraction eval runner with stored captures and a recorded accepted run.
- `hearth --version` prints the installed version.
