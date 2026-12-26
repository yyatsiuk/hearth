"""Read a self-contained semantic article when the HTTP response proves what's on the page."""

import re
from collections.abc import Iterator, Mapping
from dataclasses import replace

from hearth.engine.content import ContentNode, ContentTree, content_units, plain
from hearth.engine.detect.subscription import subscription_preview
from hearth.engine.detect.verdict import Verdict, detect, standalone_verification
from hearth.engine.direct.client import PUBLIC_HTML_CAP, RawResource
from hearth.engine.document.assemble import stats, with_empty_app, with_product_facts
from hearth.engine.extract.markdown import page_markdown
from hearth.engine.extract.markdown_headings import document_page, heading_fragment
from hearth.engine.extract.page_dates import page_dates
from hearth.engine.extract.place.own import own_place_page
from hearth.engine.extract.visible_dates import visible_dates
from hearth.engine.html import _Fragment
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Diagnostics, Document, ScrapeOptions
from hearth.output.withheld_content import access_warnings
from hearth.text.links import clean_url

# Bound both the tokenizer's input and the tree handed to recursive Markdown rendering.
_MAX_NODES = 8_192
_MAX_DEPTH = 48
_LANDMARKS = {"article", "main"}
_CLOSE_PARAGRAPH = {
    "article",
    "aside",
    "blockquote",
    "div",
    "dl",
    "footer",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "main",
    "nav",
    "ol",
    "pre",
    "section",
    "table",
    "ul",
}
_TEXT_STYLE = re.compile(
    r"\s*(?:text-align\s*:\s*(?:left|right|start|end|center|justify)|"
    r"font-style\s*:\s*(?:normal|italic|oblique)|font-weight\s*:\s*(?:normal|bold|[1-9]00))\s*",
    re.I,
)
_VOID_EXTRA = {"area", "base", "col", "embed", "param", "source", "track"}
_RENDERED = {
    "iframe",
    "object",
    "embed",
    "canvas",
    "dialog",
    "details",
    "select",
    "style",
    "noscript",
    "textarea",
    "plaintext",
    "xmp",
}
_MEDIA = {"img", "picture", "video", "audio", "math", "svg", "details", "form", "button", "input"}


class _Page(_Fragment):
    """Parse the same inline markup as API fragments while checking full-page requirements."""

    def __init__(self) -> None:
        super().__init__()
        self.requires_browser = False
        self.markers: list[str] = []
        self.nodes = 0

    def _count(self) -> None:
        self.nodes += 1
        if self.nodes > _MAX_NODES or len(self.stack) >= _MAX_DEPTH:
            raise ValueError("HTML exceeds the static reader's structural limits")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._count()
        attributes = {k: v or "" for k, v in attrs}
        self.markers.extend(
            attributes[k] for k in ("class", "id", "src", "role") if k in attributes
        )
        self.requires_browser |= _needs_rendering(tag, attributes)
        if not self.dropped:
            self._optional_ends(tag)
        super().handle_starttag(tag, attrs)
        if tag in _VOID_EXTRA:
            super().handle_endtag(tag)

    def _optional_ends(self, tag: str) -> None:
        # Legacy manuals (CERN's WWW project) omit end tags for paragraphs and list terms.
        if tag in _CLOSE_PARAGRAPH:
            super().handle_endtag("p")
        if tag in {"dt", "dd", "li"}:
            siblings = {"li"} if tag == "li" else {"dt", "dd"}
            for name, _, _ in reversed(self.stack):
                if name in {"ul", "ol", "dl"}:
                    break
                if name in siblings:
                    super().handle_endtag(name)
                    break

    def handle_data(self, data: str) -> None:
        self._count()
        super().handle_data(data)

    def unknown_decl(self, data: str) -> None:
        raise ValueError("Unrecognized HTML declaration")

    def parse_html_declaration(self, i: int) -> int:
        # Python 3.13 parses a non-CDATA "<![...]>" as a bogus comment instead of calling
        # unknown_decl, so marked sections would read statically there. Refuse them on
        # every version, as 3.12 does.
        if self.rawdata.startswith("<![", i) and not self.rawdata.startswith("<![CDATA[", i):
            raise ValueError("Unrecognized HTML declaration")
        return int(super().parse_html_declaration(i))


def _needs_rendering(tag: str, attrs: Mapping[str, str]) -> bool:
    # Scripts, styling, hidden content and delayed navigation can change what is actually readable.
    if tag == "script":
        return attrs.get("type", "").lower() not in {"application/json", "application/ld+json"}
    if tag == "link" and "stylesheet" in attrs.get("rel", "").lower().split():
        return True
    return (
        tag in _RENDERED
        or attrs.get("http-equiv", "").lower() == "refresh"
        or attrs.get("aria-hidden", "").lower() == "true"
        or any(k in {"hidden", "inert", "shadowrootmode"} or k.startswith("on") for k in attrs)
        or any(not _TEXT_STYLE.fullmatch(d) for d in attrs.get("style", "").split(";") if d.strip())
    )


def _walk(node: ContentNode) -> Iterator[ContentNode]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _evidence_text(node: ContentNode) -> str:
    # Inactive or explicitly hidden UI is no evidence of what the visitor can read.
    if node.tag in {"head", "title", "svg", "template"} or _needs_rendering(node.tag, node.attrs):
        return ""
    return " ".join((node.text, *(_evidence_text(c) for c in node.children)))


def _landmark(root: ContentNode) -> ContentNode | None:
    # If there is no authored main/article, the whole body can be the one document.
    explicit = any(n.tag in _LANDMARKS or n.attrs.get("role") == "main" for n in _walk(root))
    regions = []
    pending = [root]
    while pending:
        node = pending.pop()
        if (
            node.tag in _LANDMARKS
            or node.attrs.get("role") == "main"
            or (not explicit and node.tag == "body")
        ):
            regions.append(node)
        elif (node.tag == "#text" and node.text.strip()) or node.tag in _MEDIA:
            # A byline, a reader's reply or another section outside the article belongs to Chrome.
            return None
        elif node.tag not in {"head", "title", "nav"} and not _footer_links(node):
            pending.extend(node.children)
    return regions[0] if len(regions) == 1 else None


def _footer_links(node: ContentNode) -> bool:
    # Skip link menus. A footer with unlinked text may contain an author's credit or comments.
    if node.tag != "footer" or _text_without_links(node).strip(" \t\r\n|·•/-"):
        return False
    labels = {"privacy", "privacy policy", "terms", "terms of use", "terms of service", "contact"}
    return all(
        " ".join(plain(n).lower().split()) in labels for n in _walk(node) if n.tag == "a"
    ) and not any(n.tag in _MEDIA for n in _walk(node))


def _body(node: ContentNode) -> ContentNode:
    return replace(
        node,
        children=tuple(_body(c) for c in node.children if c.tag != "nav" and not _footer_links(c)),
    )


def _text_without_links(node: ContentNode) -> str:
    if node.tag == "a":
        return ""
    return node.text + "".join(_text_without_links(child) for child in node.children)


def _enough_prose(root: ContentNode) -> bool:
    nodes = tuple(_walk(root))
    if any(n.tag in _MEDIA for n in nodes):
        return False
    if root.tag == "body":
        # A manual's prose can also live immediately under its heading or in definition lists.
        return (
            sum(n.tag == "h1" and bool(plain(n).strip()) for n in nodes) == 1
            and any(n.tag in {"p", "dd"} for n in nodes)
            and content_units(_text_without_links(root)) >= 50
        )
    # Headline lists and loading shells may have many words outside actual paragraphs.
    return (
        any(n.tag in {"h1", "h2"} and plain(n).strip() for n in nodes)
        and content_units(" ".join(_text_without_links(n) for n in nodes if n.tag == "p")) >= 50
    )


def _failure(raw: RawResource, verdict: Verdict, title: str = "") -> Document:
    return Document(
        url=raw.url,
        final_url=raw.final_url,
        status=verdict.status,
        tier="direct",
        http_status=raw.status,
        title=title or None,
        block=verdict.block,
        meta={"html_source": "http"},
        fetched_at=raw.fetched_at,
        diagnostics=Diagnostics(warnings=verdict.warnings),
    )


def _parse(raw: RawResource) -> tuple[_Page, ContentNode] | None:
    # Only accept UTF-8 source; Chrome applies the HTML encoding sniffing rules for other pages.
    charset = re.search(r"""charset\s*=\s*["']?([\w-]+)""", raw.headers["content-type"], re.I)
    if charset and charset[1].lower() not in {"utf-8", "utf8", "us-ascii"}:
        return None
    page = _Page()
    try:
        source = raw.body.decode("utf-8-sig")
        if "\x00" in source:
            return None
        page.feed(source)
        page.close()
        if any(tag not in {"html", "body", "div"} for tag, _, _ in page.stack[1:]):
            return None
        return page, page.tree(raw.final_url).root
    except (ValueError, AssertionError):
        # HTMLParser rejects malformed declarations and unparsable numeric character references.
        return None


def read_html(raw: RawResource, options: ScrapeOptions) -> Document | None:  # noqa: PLR0911
    """Return direct HTML or a confirmed refusal; None leaves extraction to the browser."""
    if raw.headers.get("content-type", "").partition(";")[0].strip().lower() != "text/html":
        return None
    if own_place_page(raw.final_url):
        return None  # A shop page names the reader's place; the snapshot readers withhold it.
    if (
        raw.status not in {200, 400, 405, 415}
        or raw.headers.get("cf-mitigated", "").lower() == "challenge"
    ):
        verdict = detect(raw.status, raw.headers, raw.final_url, "", "", "")
        return _failure(raw, verdict) if verdict.status != "ok" else None
    if (
        len(raw.body) > PUBLIC_HTML_CAP
        or options.screenshots
        or options.include_images
        or options.wait_for
        or options.mode != "main"
        or "content-range" in raw.headers
        or "refresh" in raw.headers
        or "attachment" in raw.headers.get("content-disposition", "").lower()
        or "stylesheet" in raw.headers.get("link", "").lower()
    ):
        return None
    parsed = _parse(raw)
    if parsed is None:
        return None
    page, root = parsed
    nodes = tuple(_walk(root))
    title = next((" ".join(plain(n).split()) for n in nodes if n.tag == "title"), "")
    visible = _evidence_text(root)
    # CSS and JS can expose different content; only an explicit, standalone verification
    # title plus its visible prompt can establish a wall from such a source.
    if page.requires_browser and not standalone_verification(title, visible):
        return None
    verdict = detect(
        raw.status,
        raw.headers,
        raw.final_url,
        title,
        visible,
        " ".join(page.markers),
        rendered=not page.requires_browser,
        requested_url=raw.url,
    )
    if verdict.block is not None and verdict.block.kind == "not_rendered":
        return None  # The page says it is still loading: a browser draws what follows.
    if verdict.status != "ok":
        return _failure(raw, verdict, title)
    if (
        raw.status != 200
        or page.requires_browser
        or verdict.warnings
        or (region := _landmark(root)) is None
    ):
        return None
    body = _body(region)
    if not _enough_prose(body):
        return None
    return _document(raw, options, nodes, body, title)


def _document(
    raw: RawResource,
    options: ScrapeOptions,
    nodes: tuple[ContentNode, ...],
    body: ContentNode,
    title: str,
) -> Document | None:
    base_href = next((n.attrs["href"] for n in nodes if n.tag == "base" and "href" in n.attrs), "")
    base = clean_url(base_href, raw.final_url) or raw.final_url
    page = document_page(raw.final_url)
    markdown, unfilled = page_markdown(
        ContentTree(heading_fragment(body, base, page), base), options
    )
    if unfilled:
        return None  # Give the browser a chance to fill in the displayed fields.
    links = tuple(
        dict.fromkeys(
            url
            for n in nodes
            if n.tag == "a"
            and (url := clean_url(n.attrs.get("href", ""), base))
            and url.startswith(("http://", "https://"))
        )
    )
    # The fragment parser drops scripts; the layout-free snapshot retains JSON-LD.
    meta = {"html_source": "http"}
    try:
        snapshot = layout_free_snapshot(raw)
    except ValueError:  # Too large or unparsable for the layout-free reader.
        snapshot = None
    if snapshot:
        # Like the other preview warnings above, leave this page to the rendered reader.
        if subscription_preview(snapshot, content_units(plain(body))):
            return None
        meta.update(visible_dates(snapshot))
        meta.update(
            page_dates(snapshot.root, raw.headers, raw.fetched_at, (raw.url, raw.final_url)).meta()
        )
    for n in nodes:
        if n.tag == "meta" and n.attrs.get("name", "").lower() in {"author", "description"}:
            meta.setdefault(n.attrs["name"].lower(), n.attrs.get("content", ""))
        if n.tag == "html" and n.attrs.get("lang"):
            meta["lang"] = n.attrs["lang"]
    document = Document(
        url=raw.url,
        final_url=raw.final_url,
        status="ok",
        http_status=raw.status,
        tier="direct",
        title=title or None,
        markdown=markdown,
        links=links,
        meta=meta,
        stats=stats(markdown, links),
        diagnostics=Diagnostics(warnings=access_warnings(markdown)),
        fetched_at=raw.fetched_at,
    )
    return (
        with_empty_app(with_product_facts(document, snapshot), snapshot) if snapshot else document
    )
