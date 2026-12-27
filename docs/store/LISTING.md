# Chrome Web Store listing

Version 1.6.0 is [published](https://chromewebstore.google.com/detail/hearth-connected-reader/mgpffobhheklacjcpcpbbopniofojkmb).
Version 1.7.0 was sent on 2026-12-27 and publishes itself once Google approves it. These are the texts
for the store's forms, written for 1.7.0. Build the package with
`python -m hearth.connected_browser.package dist`.

## Name (at most 75 characters)

Hearth connected reader

## Summary (at most 132 characters, the manifest description)

Lets hearth, a reader on your computer, open a page in a background tab of your Chrome so your AI agent can read it.

## Description

Hearth connected reader is the browser half of hearth, a local web reader for AI agents.
It needs hearth on the same computer (macOS or Linux; free and open source). After you add the
extension, a page opens with one command to paste. It installs hearth and connects the two.

When you or your agent ask hearth for a page or a file such as a PDF, the extension opens it in a background tab of
your Chrome, lets it load, hands its text to hearth on the same computer and closes the tab.
It opens the page as you, with the access you already have. A page you cannot open yourself,
it cannot open either. Sites may still ask you to sign in or to prove you are human.

What you should know before installing:

- Chrome gives the extension access to all sites when you add it. Agents on this computer that
  use hearth can then read any site as you, including pages you are signed in to. It works only
  while any-site access is also on in hearth. hearth stays out of banks, mail, health portals
  and similar sites, but its list cannot know every private site. At any time, "Choose sites
  instead" in the extension limits it to the sites you add.
- On a page that shows a Cloudflare "verify you are human" checkbox, the extension clicks it
  once in the tab it opened. You can turn this off in hearth's settings.
- Chrome shows its "is debugging this browser" banner during a read. You can cancel there.
- Pages go to hearth on your computer and from there to the agent you use. The developer
  receives nothing.

## Single purpose

Let the hearth program on your own computer read a web page or file that you or your AI agent ask
for, by opening it in a background tab of your Chrome with the access you already have.

## Permission reasons

- `debugger`: used only on the tab the extension itself opens for a read. It captures the
  page's document snapshot, holds requests to protected sites so they can be refused,
  reads the response status and headers, takes a file (a PDF, a document, a data file) that
  the address answers with so that Chrome does not download it, keeps forms from being sent, lets the page render in
  a background tab, and clicks a Cloudflare checkbox.
- `nativeMessaging`: the only way the extension talks to hearth on the same computer, which
  asks for reads and receives the result.
- `declarativeNetRequestWithHostAccess`: adds one Content-Security-Policy header to the tab
  being read, to block its pop-ups, downloads, frames and embedded objects.
- `storage`: remembers the sites you allowed, your choices and the tab to clean up.
- `alarms`: wakes the extension to reconnect to hearth after Chrome suspends it.
- Host permissions `http://*/*` and `https://*/*`, asked at install: hearth opens whatever
  address you or your agent name, so the sites cannot be listed in advance. "Choose sites
  instead" limits reading to the sites you add; the extension then refuses every other address.

## Remote code

No. All code is in the package. Scripts it runs in a page are fixed strings in the package.

## Test instructions for the reviewer (at most 500 characters)

1. On macOS or Linux run `uv tool install hearth-reader && hearth setup --from-store` in Terminal
   (uv: docs.astral.sh/uv).
2. Add the extension. Its welcome page moves on by itself once hearth answers.
3. Run `hearth scrape https://example.org --browser connected`. The page opens in a background tab,
   and the extension's window shows the read.
4. **Pause** in the window stops reads. **Site access**, **Only sites I choose** limits them to
   sites you add.

## Data use form

| Category | Answer | Why |
| --- | --- | --- |
| Personally identifiable information | Yes | a page you read can contain it |
| Health information | Yes | a page you read can contain it |
| Financial and payment information | Yes | a page you read can contain it |
| Authentication information | No | no cookies or passwords are read; see the privacy policy on tokens in page code |
| Personal communications | Yes | a page you read can contain it |
| Location | No | not collected |
| Web history | Yes | addresses of the pages it opens; the sites you allowed |
| User activity | No | clicks, keys and your own tabs are not watched |
| Website content | Yes | the document of each page read, or the file |

Certify all three: data is not sold to third parties; it is not used or transferred for
purposes unrelated to the single purpose; it is not used to decide creditworthiness or for
lending.

## Privacy policy URL

The public address of `docs/PRIVACY.md` once it is on the default branch.

## Icons

`src/hearth/connected_browser/extension/icon{16,32,48,128}.png`, rendered with `rsvg-convert`
from `assets/hearth-icon-16.svg` (16) and `assets/hearth-icon.svg` (the others; 128 has the
artwork 96 high with transparent padding).

## Store ID

`mgpffobhheklacjcpcpbbopniofojkmb`, given at the first upload; `STORE_EXTENSION_ID` in
`src/hearth/connected_browser/protocol.py`. Version 0.1.0 of hearth refuses the store copy.
