# Privacy policy: Hearth connected reader

This policy covers the Chrome extension "Hearth connected reader" and what the program it
works with, hearth, does with the pages read through it. Both run on your computer. The
project runs no server that receives your pages, and the extension sends no analytics.

## What the extension does

When hearth on your computer asks for a web page or a file, the extension opens it in a background tab
of your Chrome, as you: with the sign-in and access that Chrome already has for that site. It
closes that tab afterwards. You see Chrome's banner that says the extension is debugging
the browser while it reads. The visit can appear in your browsing history, the page's own
scripts run as they would for you, and the site may treat it as your visit.

On a page that shows a Cloudflare "verify you are human" checkbox, the extension clicks that
checkbox once in the tab it opened. This is on by default; `click_checks = false` under
`[connected_browser]` in hearth's `config.toml` turns it off.

## What is read

Only from the tabs the extension opens for a read:

- the page's address, final address after redirects, title, HTTP status and the
  `content-type`, `retry-after` and Cloudflare challenge response headers;
- a snapshot of the main document: its text, element attributes, layout and styles. This can
  hold anything the page shows you, including personal, financial or health information and
  private messages. Embedded frames are left out;
- when the address answers with a file hearth can read (a PDF, an office document, a data or
  text file) instead of a page: the whole file, and the `content-disposition` header, which can
  hold its name. Chrome does not show or download the file. For any other kind of file, nothing
  of its content;
- for diagnosing slow pages, the origin, path (without the query) and timing of up to 20
  requests that page made.

It does not ask Chrome for your cookies, saved passwords or history, and what you type into
your own tabs is not read. A snapshot can include values written into the page's code, such
as a pre-filled field or a security token; hearth removes form fields, editable areas and
token tags before it produces the text. hearth also tries to remove your name and saved
addresses that a page shows. This removal is best effort: check what you share. Nothing is
removed from a file.

The extension also tells hearth which sites you allowed, whether it may read all sites, and
your "Connect when Chrome starts" choice.

## Where it goes

From the extension to the hearth program on the same computer, through Chrome native
messaging. hearth turns it into text and returns it to whatever asked: you on the command
line, or the AI agent you use. That agent may send the text to its own provider; its
policy applies to that. Choose your agent with this in mind.

If a public page cannot be read, because the site refuses, the page is gone or the site is
down, hearth may look for a copy of it, also after your Chrome could not read it. For that it
sends the page's address to the Internet Archive (`archive.org`), or a paper's DOI to
`api.openalex.org`. It sends nothing you saw on the page, and no address with a sign-in or
an access key in it. `archive = false` and `open_copy = false` under `[recovery]` in
`config.toml` turn this off.

The Chrome Web Store copy (version 1.7.0) may read all sites from installation, until you press
"Choose sites instead". The earlier version 1.6.0 may do so only if you pressed "Allow all sites"
and confirmed, until you press "Remove all-site access" or Chrome updates it. The copy loaded from a
folder may do so only if you turned any-site access on.
While all sites are allowed and any-site access is on in hearth, agents on your computer that
use hearth can read unprotected sites as you without asking each time, and hearth may use your
Chrome on its own when a site refuses its separate public browser. Sites on hearth's
protected list are refused unless you made an exception for them.

## What is stored, and for how long

In Chrome, by the extension, until you remove it: the sites you allowed or asked to allow,
your settings, whether you chose single sites instead of all, and whether you pressed Pause.
For the current Chrome session: the number of the tab it opened, reconnection state, why it
last could not connect, and the latest read for its window to show: the site's host name
(not the full address), the time, and whether it worked and if not why. For a site you had
not allowed, including one an agent only asked for, it also keeps the scheme and port. These
end with the Chrome session.

On your computer, by hearth, in its folder (`~/.hearth` unless you set `HEARTH_HOME`):

- pages and files read through your Chrome are not cached, and a file is held in memory only,
  until it is read. A copy is written only where you or your
  agent ask hearth to save one (`-o`, `save`);
- a journal of reads in `logs/reads/`: the site's host name (not the full address), time,
  result, size in words and the programs that asked. Files older than 90 days are deleted;
- hearth's log, `logs/hearthd.jsonl`, with host names, not full addresses. It is rotated by
  size (10 MB, three old files by default);
- to limit automatic reads: a hash of each site's origin and the time, dropped after an hour
  at the next automatic read;
- to count clicks on Cloudflare checkboxes (`check-clicks.sqlite3`): the site's host name, the
  time, and whether the page opened. Dropped after 90 days, at the next click;
- the connection's own files (`browser/`), and your site lists and choices in `config.toml`.

## How to remove it

1. Remove the extension in `chrome://extensions`. Chrome deletes what it stored.
2. Run `hearth browser access off` (or `hearth browser uninstall`). This removes the files
   that let Chrome start hearth.
3. To delete hearth's records, delete the files listed above, or the whole hearth folder,
   which also deletes hearth's cache and library.

To stop reads at any time: click **Pause** in the extension, or take away its site
access in Chrome's extension settings.

## Use of the data

Data is used only to return the page to the person who asked. It is not sold, not used for
advertising, profiling or credit decisions, and the project's authors cannot see it. The use
of information received from Chrome APIs adheres to the
[Chrome Web Store User Data Policy](https://developer.chrome.com/docs/webstore/program-policies/),
including the Limited Use requirements.

## Contact

[Open an issue](https://github.com/yyatsiuk/hearth/issues) in the hearth repository.
