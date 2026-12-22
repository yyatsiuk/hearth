"""Small documentation site owned by the test suite, for manual service checks."""

import contextlib
import gzip
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

_DOTS_STYLE = (
    "<style>@keyframes pulse{0%{opacity:.2}50%{opacity:1}100%{opacity:.2}}"
    ".dot{display:inline-block;width:8px;height:8px;margin:2px;border-radius:50%;"
    "background:#999;animation:pulse 1s infinite}</style>"
)

_LEDGER = (
    "<title>Ledger retries</title><main><h1>Ledger retries</h1>"
    + "<p>Every retry of a payment carries the key of its first attempt, so the ledger "
    "applies it exactly once.</p>" * 6 + "</main>"
)


class Handler(BaseHTTPRequestHandler):
    server: ThreadingHTTPServer
    hits: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        self.hits.append(self.path)
        host = f"http://127.0.0.1:{self.server.server_port}"
        if self.path == "/slow-parsing-head":
            head = b"<!doctype html><html><head><title>Delayed body</title>"
            body = (
                b"</head><body><main><h1>Delayed parsed article</h1>"
                b"<p>The body arrived after an incomplete head-only document.</p>"
                b"</main></body></html>"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(head) + len(body)))
            self.end_headers()
            self.wfile.write(head)
            self.wfile.flush()
            time.sleep(3.4)
            with contextlib.suppress(BrokenPipeError):
                self.wfile.write(body)
            return
        if self.path == "/peer-redirect":
            self.send_response(302)
            self.send_header("Location", "/peer-final")
            self.end_headers()
            return
        pages = {
            "/navigate-to-delayed-body": (
                "<title>Navigation shell</title><p>Preparing the article.</p>"
                "<script>setTimeout(() => location.assign('/slow-parsing-head'), 100)</script>"
            ),
            "/shared-worker": (
                "<h1>Shared worker fixture</h1><p>Public article.</p>"
                "<script>window.worker = new SharedWorker('/shared-worker.js');</script>"
            ),
            "/shared-worker.js": "fetch('/denied-worker'); onconnect = () => {};",
            "/denied-worker": "Worker secret must not be requested.",
            "/peer-final": "<h1>Private peer secret</h1>",
            "/peer-download": "Private peer download secret",
            "/breadcrumb-shell": (
                "<title>Deferred article</title><main>"
                "<header>Product documentation</header><nav>Section menu</nav>"
                "<div><a href='/'>Home</a> &gt; <a href='/guide'>Guide</a> &gt; </div>"
                "<div id='article'></div><footer>Copyright Example Documentation</footer>"
                "</main><script>setTimeout(() => document.querySelector('#article').innerHTML = "
                "'<h1>Hydrated breadcrumb article</h1><p>"
                "The complete article arrived after the unlabelled breadcrumb shell.</p>'"
                ", 1000);</script>"
            ),
            # Redoc's shape: a custom element whose only text is "Loading ..." until the
            # script has parsed the API description.
            "/loading-placeholder": (
                "<title>API reference</title><main><article><redoc>"
                "<div>Loading ...</div></redoc></article></main><script>"
                "setTimeout(() => document.querySelector('redoc').innerHTML = "
                "'<h1>Containers</h1><p>"
                "Create a container from an image with the given configuration.</p>'"
                ", 1200);</script>"
            ),
            # The Redoc demo's shape: no main region, a toolbar beside a status loader.
            "/loading-status": (
                "<title>API demo</title><nav><a href='/'>Home</a> <label>Cors</label></nav>"
                "<div id='spec'><div role='status' style='width:300px;height:80px'>"
                "<p>Loading..</p></div></div><script>"
                "setTimeout(() => document.querySelector('#spec').innerHTML = "
                "'<h1>Orders</h1><p>"
                "Place an order for the products on the menu.</p>'"
                ", 1200);</script>"
            ),
            # An article with a loader below it that never clears (a comments widget).
            "/loading-status-beside-article": (
                "<title>Harbour notes</title><main><article><h1>Harbour notes</h1>"
                + "<p>The harbour master opens the lock gates two hours before high water and "
                "calls every waiting vessel in by radio in the order it arrived.</p>"
                * 6
                + "</article></main><div role='status' style='width:300px;height:80px'>"
                "<p>Loading...</p></div>"
            ),
            # A spinner with no role, label or text: three dots that pulse without end,
            # beside a notice, until the report is drawn (a Weights & Biases report).
            "/spinner-unlabelled": (
                "<title>Run report</title>"
                + _DOTS_STYLE
                + "<header><a href='/'>Reports</a> <a href='/login'>Log in</a></header>"
                "<main><p>Scheduled maintenance tonight from six to seven; expect delays.</p>"
                "<div id='report'><span class='dot'></span><span class='dot'></span>"
                "<span class='dot'></span></div></main><script>"
                "setTimeout(() => document.getElementById('report').innerHTML = "
                "'<h1>Layer normalisation</h1>' + '<p>Layer normalisation rescales the "
                "activations of one layer for each example on its own, so it does not depend "
                "on the batch size.</p>'.repeat(4), 1500);</script>"
            ),
            # The same dots below an article that is already there (a feed still loading).
            "/spinner-beside-article": (
                "<title>Harbour notes</title>" + _DOTS_STYLE + "<main><article>"
                "<h1>Harbour notes</h1>"
                + "<p>The harbour master opens the lock gates two hours before high water and "
                "calls every waiting vessel in by radio in the order it arrived.</p>"
                * 6
                + "</article><div><span class='dot'></span><span class='dot'></span></div></main>"
            ),
            # A short page with a large endless animation: decoration, not a spinner.
            "/animated-banner-short-page": (
                "<title>Launch day</title>"
                + _DOTS_STYLE
                + "<main><h1>Launch day</h1><p>The new release ships on Friday.</p>"
                "<div class='dot' style='width:600px;height:300px;border-radius:0'></div></main>"
            ),
            # A page that says in its own words that its text is still being prepared; the
            # text arrives after the 2.5 s a quiet page is given.
            "/wait-notice": (
                "<meta charset='utf-8'><title>Bus timetable</title><header><a href='/'>Home</a>"
                "</header><div id='body'><h1>Bus timetable</h1><p>Preparing the timetable. "
                "Please wait a few seconds until the page has loaded.</p></div><script>"
                "setTimeout(() => document.querySelector('#body').innerHTML = "
                "'<h1>Bus timetable</h1><p>The coast line runs every ten minutes from six "
                "to nine.</p>', 3600);</script>"
            ),
            # A dashboard's filters and a line that names what is still being fetched.
            "/loading-line-beside-filters": (
                "<meta charset='utf-8'><title>Harbour dashboard</title><header><a href='/'>Home"
                "</a></header><main><p>Filter by year</p><p>2025</p><div id='rows'>Loading table "
                "data...</div></main><script>setTimeout(() => "
                "document.querySelector('#rows').innerHTML = '<table><tr><th>Harbour</th><th>"
                "Ships</th></tr><tr><td>North quay</td><td>412</td></tr><tr><td>South quay</td>"
                "<td>388</td></tr></table>', 3600);</script>"
            ),
            # A finished short post above a comments widget that never answers.
            "/loading-comments-short-post": (
                "<meta charset='utf-8'><title>First post</title><main><h1>First post</h1><p>The "
                "garden opens again in April.</p><div>Loading comments...</div></main>"
            ),
            "/loading-placeholder-forever": (
                "<meta charset='utf-8'><title>API reference</title>"
                "<header><a href='/'>Docs</a></header>"
                "<main><article><div>Loading\u2026</div></article></main>"
            ),
            "/static-heading-only": "<title>Static heading</title><main><h1>Readme</h1></main>",
            "/static-unicode-prose": (
                "<meta charset='utf-8'><title>Static Unicode prose</title>"
                "<main><p>具体的な手順を説明します。</p></main>"
            ),
            "/loading-shell": (
                "<title>Public report</title><header>Product Docs Log in Sign up</header>"
                "<main><div role='progressbar' aria-label='Loading report' "
                "style='width:30px;height:10px'></div></main><script>"
                "setTimeout(() => document.querySelector('main').innerHTML = "
                "'<h1>Hydrated report</h1><p>"
                "The article arrived after the chrome shell settled.</p>'"
                ", 3000);</script>"
            ),
            "/static-hidden-loader": (
                "<title>Static report</title><div role='progressbar' style='display:none'></div>"
                "<main><h1>Static report</h1><p>Already readable without waiting for hidden UI.</p>"
                "</main>"
            ),
            "/staged-loading-shell": (
                "<title>Public report</title><header>Product Docs Log in Sign up</header>"
                "<main><div role='progressbar' aria-label='Loading application' "
                "style='width:30px;height:10px'></div></main><script>"
                "setTimeout(() => document.querySelector('main').innerHTML = "
                "`<a href='#article' style='opacity:0'>Skip to article</a>"
                "<div style='width:30px;height:10px;background:gray'></div>`, 600);"
                "setTimeout(() => document.querySelector('main').innerHTML = "
                "'<h1>Hydrated report</h1><p>Article content follows both loading stages.</p>'"
                ", 3000);</script>"
            ),
            "/static-contents-wrapper": (
                "<title>Static contents</title><main style='display:contents'>"
                "<div style='display:contents'>"
                "Static prose can render through a wrapper without its own layout box."
                "</div></main>"
            ),
            "/static-hidden-main": (
                "<title>Responsive static report</title><main style='display:none'></main>"
                "<main><h1>Visible static report</h1>"
                "<p>The hidden responsive container is not a pending article.</p></main>"
            ),
            "/cross-frame": (
                '<h1>Parent article</h1><iframe src="http://localhost:'
                f'{self.server.server_port}/cross-child"></iframe>'
            ),
            "/cross-child": "<h2>Independent origin</h2><p>Cross-origin prose survives.</p>",
            "/offscreen": (
                "<style>.hidden-trap { display:none }</style>"
                "<main><h1>Virtualised article</h1><div style='height:20000px'></div>"
                "<section style='content-visibility:auto;contain-intrinsic-size:200px'>"
                "<p>Offscreen content remains readable without a layout box.</p>"
                "<p style='display:none'>Nested hidden trap must remain hidden.</p>"
                "<p class='hidden-trap'>Stylesheet hidden trap must remain hidden.</p>"
                "</section><p style='display:none'>Hidden trap must remain hidden.</p></main>"
            ),
            "/": (
                "<title>Fixture docs</title><h1>Documentation</h1>"
                '<a href="/guide">Guide</a><a href="/api">API</a>'
                '<a href="/private">Private</a><a href="/missing">Missing</a>'
            ),
            "/guide": (
                "<title>Guide</title><h1>Guide</h1><p>First steps.</p>"
                '<a href="/guide/next">Next</a>'
            ),
            "/api": '<title>API</title><h1>API</h1><p>Reference.</p><a href="/">Home</a>',
            "/guide/next": "<title>Next</title><h1>Next</h1><p>Further reading.</p>",
            # Medium's shape (article-medium-airbnb): the server sends the article and the
            # page's script then draws an error screen over it.
            "/error-screen-after-scripts": _LEDGER
            + "<script>setTimeout(() => {document.title = 'Blog'; document.body.innerHTML = "
            "'<main><h1>500</h1><p>Sorry, something went wrong on our end. Reload the page "
            "or read another post.</p></main>'}, 0);</script>",
            # A site that is down sends the error screen itself.
            "/error-screen-served": (
                "<title>Blog</title><main><h1>500</h1><p>Sorry, something went wrong on our "
                "end. Reload the page or read another post.</p></main>"
            ),
            "/private": "<title>Private</title><p>Robots exclusion must prevent this fetch.</p>",
            "/robots.txt": f"User-agent: *\nDisallow: /private\nSitemap: {host}/sitemap.xml\n",
            "/sitemap.xml": (
                f"<sitemapindex><sitemap><loc>{host}/pages.xml.gz</loc></sitemap></sitemapindex>"
            ),
            "/pages.xml.gz": (
                f"<urlset><url><loc>{host}/guide</loc></url>"
                f"<url><loc>{host}/api</loc></url></urlset>"
            ),
        }
        payload = pages.get(self.path)
        data = (payload or "Not found").encode()
        if self.path.endswith(".gz"):
            data = gzip.compress(data)
        self.send_response(200 if payload is not None else 404)
        self.send_header(
            "Content-Type",
            "application/javascript"
            if self.path.endswith(".js")
            else "text/plain"
            if self.path == "/peer-download"
            else "application/gzip"
            if self.path.endswith(".gz")
            else "text/html",
        )
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return None


@contextmanager
def fixture_site() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
