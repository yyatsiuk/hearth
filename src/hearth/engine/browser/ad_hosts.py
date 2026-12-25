"""Ad and tracker hosts the reader's Chrome does not load (docs/DESIGN.md section 5, Ad hosts).

A page's requests to a listed host, or to any subdomain of one, are refused before they leave
Chrome. The page's own main document never is. The list is a plain data file written by hand
(`ad_hosts.txt`); published blocklists are not permissively licensed (AGENTS.md rule 6).
"""

from __future__ import annotations

from functools import lru_cache
from importlib.resources import files
from types import MappingProxyType
from urllib.parse import urlsplit

from hearth.engine.archive.wayback import unwrap

# Hosts that must never be listed, whatever they also serve: refusing them would hide content,
# break the page itself, or keep hearth from seeing and reporting a check it must report. A
# listed entry may not be one of these, a subdomain of one, or a parent of one; the unit test
# `test_ad_hosts_list_hygiene` enforces it in both directions. Names are specific on purpose
# where a company also runs ad hosts (`adservice.google.com` is listed, `www.google.com`
# serves reCAPTCHA and is not).
NEVER_LISTED: MappingProxyType[str, frozenset[str]] = MappingProxyType(
    {
        "content delivery and asset hosts": frozenset(
            {
                "cloudfront.net",
                "akamai.net",
                "akamaihd.net",
                "akamaized.net",
                "akamaiedge.net",
                "edgekey.net",
                "edgesuite.net",
                "fastly.net",
                "fastly.com",
                "fastlylb.net",
                "jsdelivr.net",
                "unpkg.com",
                "cdnjs.cloudflare.com",
                "cloudflare.com",
                "cloudflare.net",
                "gstatic.com",
                "fonts.googleapis.com",
                "ajax.googleapis.com",
                "storage.googleapis.com",
                "www.googleapis.com",
                "googleusercontent.com",
                "bootstrapcdn.com",
                "code.jquery.com",
                "azureedge.net",
                "azurefd.net",
                "b-cdn.net",
                "bunnycdn.com",
                "cloudinary.com",
                "imgix.net",
                "wp.com",
                "githubusercontent.com",
                "githubassets.com",
                "typekit.net",
                "use.fontawesome.com",
                "kit.fontawesome.com",
                "cdn.shopify.com",
                "squarespace-cdn.com",
                "wixstatic.com",
                "parastorage.com",
            }
        ),
        "comment and discussion widgets": frozenset(
            {
                "disqus.com",
                "disquscdn.com",
                "utteranc.es",
                "giscus.app",
                "commento.io",
                "hyvor.com",
                "talk.hyvor.com",
                "coralproject.net",
                "viafoura.co",
                "viafoura.net",
                "spot.im",
                "openweb.com",
                "discourse.org",
                "connect.facebook.net",
                "facebook.com",
                "intensedebate.com",
                "remark42.com",
            }
        ),
        "video and audio embeds": frozenset(
            {
                "youtube.com",
                "youtube-nocookie.com",
                "ytimg.com",
                "googlevideo.com",
                "vimeo.com",
                "vimeocdn.com",
                "wistia.com",
                "wistia.net",
                "brightcove.com",
                "brightcove.net",
                "brightcovecdn.com",
                "jwplayer.com",
                "jwpcdn.com",
                "jwplatform.com",
                "dailymotion.com",
                "dmcdn.net",
                "twitch.tv",
                "spotify.com",
                "scdn.co",
                "soundcloud.com",
                "sndcdn.com",
                "podcasts.apple.com",
                "embed.podcasts.apple.com",
                "libsyn.com",
                "simplecast.com",
                "buzzsprout.com",
                "anchor.fm",
                "megaphone.fm",
                "ted.com",
                "loom.com",
                "streamable.com",
                "mux.com",
                "kaltura.com",
                "boltdns.net",
            }
        ),
        "social post embeds": frozenset(
            {
                "platform.twitter.com",
                "syndication.twitter.com",
                "platform.x.com",
                "syndication.x.com",
                "twimg.com",
                "instagram.com",
                "cdninstagram.com",
                "fbcdn.net",
                "www.tiktok.com",
                "www.linkedin.com",
                "embed.reddit.com",
                "redditmedia.com",
                "assets.pinterest.com",
                "threads.net",
                "bsky.app",
            }
        ),
        "maps": frozenset(
            {
                "maps.googleapis.com",
                "maps.google.com",
                "openstreetmap.org",
                "mapbox.com",
                "arcgis.com",
                "arcgisonline.com",
                "here.com",
                "www.bing.com",
                "virtualearth.net",
                "maptiler.com",
                "carto.com",
                "leafletjs.com",
            }
        ),
        "code sandboxes and embedded code": frozenset(
            {
                "codepen.io",
                "cdpn.io",
                "jsfiddle.net",
                "codesandbox.io",
                "csb.app",
                "stackblitz.com",
                "stackblitz.io",
                "replit.com",
                "glitch.me",
                "glitch.com",
                "observablehq.com",
                "jsbin.com",
                "gist.github.com",
                "github.com",
                "runkit.com",
                "godbolt.org",
                "jupyter.org",
                "mybinder.org",
            }
        ),
        "login and payment providers": frozenset(
            {
                "accounts.google.com",
                "apis.google.com",
                "appleid.apple.com",
                "apple.com",
                "login.microsoftonline.com",
                "login.live.com",
                "auth0.com",
                "okta.com",
                "clerk.com",
                "firebaseapp.com",
                "identitytoolkit.googleapis.com",
                "stripe.com",
                "stripe.network",
                "paypal.com",
                "paypalobjects.com",
                "braintreegateway.com",
                "braintree-api.com",
                "adyen.com",
                "checkout.com",
                "klarna.com",
                "pay.google.com",
                "payments.amazon.com",
                "squareup.com",
                "shopify.com",
            }
        ),
        "consent managers": frozenset(
            {
                "cookielaw.org",
                "onetrust.com",
                "cookiebot.com",
                "consensu.org",
                "cmp.quantcast.com",
                "quantcast.com",
                "trustarc.com",
                "truste.com",
                "didomi.io",
                "privacy-center.org",
                "privacy-mgmt.com",
                "sp-prod.net",
                "usercentrics.eu",
                "iubenda.com",
                "termly.io",
                "osano.com",
                "cdn-cookieyes.com",
                "cookieyes.com",
                "consentmanager.net",
                "fundingchoicesmessages.google.com",
                "cookie-script.com",
                "civiccomputing.com",
                "evidon.com",
                "crownpeak.com",
                "privacymanager.io",
                "cmp.inmobi.com",
                "ketchcdn.com",
                "transcend.io",
            }
        ),
        "bot checks and challenges": frozenset(
            {
                "www.google.com",
                "recaptcha.net",
                "hcaptcha.com",
                "challenges.cloudflare.com",
                "datadome.co",
                "captcha-delivery.com",
                "perimeterx.net",
                "px-cdn.net",
                "px-cloud.net",
                "pxchk.net",
                "humansecurity.com",
                "arkoselabs.com",
                "funcaptcha.com",
                "geetest.com",
                "kasada.io",
                "friendlycaptcha.com",
                "incapsula.com",
                "imperva.com",
                "akamai.com",
                "aws.amazon.com",
                "awswaf.com",
                "perimeterx.com",
                "hsprotect.net",
                "shapesecurity.com",
                "perfdrive.com",
                "netacea.net",
                "queue-it.net",
                "fpjs.io",
                "fpjscdn.net",
                "fingerprint.com",
                "siftscience.com",
                "sift.com",
                "forter.com",
                "riskified.com",
                "online-metrix.net",
            }
        ),
        # Refusing a meter's script would read past a paywall: the wall must load, be seen
        # and be reported like any other.
        "paywalls and subscription meters": frozenset(
            {
                "piano.io",
                "tinypass.com",
                "cxense.com",
                "poool.fr",
                "zephr.com",
                "pelcro.com",
                "laterpay.net",
                "memberful.com",
                "wallkit.net",
                "steadyhq.com",
                "evolok.net",
                "blueconic.net",
                "arcpublishing.com",
                "news.google.com",
            }
        ),
    }
)


@lru_cache(maxsize=1)
def parse_hosts(text: str) -> frozenset[str]:
    """One host per line; `#` starts a comment; blank lines are ignored."""
    hosts = set()
    for line in text.splitlines():
        entry = line.split("#", 1)[0].strip().lower().rstrip(".")
        if entry:
            hosts.add(entry)
    return frozenset(hosts)


def listed_hosts() -> frozenset[str]:
    """Read the small packaged list per page. Unchanged text reuses the parsed set."""
    return parse_hosts(files("hearth.engine.browser").joinpath("ad_hosts.txt").read_text("utf-8"))


def entry(host: str, hosts: frozenset[str]) -> str | None:
    """The listed entry that covers `host` (itself or a parent domain), else None.

    A look-alike name is not covered: `notdoubleclick.net` is not `doubleclick.net`.
    """
    name = host.lower().rstrip(".")
    while name:
        if name in hosts:
            return name
        # Step to the parent at a label boundary only.
        _, _, name = name.partition(".")
    return None


def listed(host: str, hosts: frozenset[str]) -> bool:
    """True for a listed host or any subdomain of one."""
    return entry(host, hosts) is not None


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


class AdBlock:
    """Refusals for one page read; the count goes into `Document.meta`.

    The page's own main document is never refused. A page that is itself on a listed site
    (an ad company's own web site) also loads that site's hosts: there they are the page's
    own scripts and styles, not a third party's ads. The site follows the main document
    through redirects.
    """

    def __init__(self, hosts: frozenset[str], page_url: str = "") -> None:
        self._hosts = hosts
        self._own = entry(_host(page_url), hosts) if hosts else None
        self.refused = 0

    def refuses(self, url: str, *, main_document: bool) -> bool:
        """Whether a request is refused before it leaves Chrome."""
        if not self._hosts:
            return False
        # What an archive stored from a listed host is that host's ad or tracker still.
        covering = entry(_host(unwrap(url)), self._hosts)
        if main_document:
            self._own = covering
            return False
        if covering is None or covering == self._own:
            return False
        self.refused += 1
        return True

    def meta(self) -> dict[str, str]:
        return {"blocked_requests": str(self.refused)} if self.refused else {}
