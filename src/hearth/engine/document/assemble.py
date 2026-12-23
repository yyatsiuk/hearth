"""Build the public result from extraction values."""

from dataclasses import replace

from hearth.config.connected_browser.catalog import public_listing, public_shop
from hearth.engine import core
from hearth.engine.adapters.github_repo import reading as repository_reading
from hearth.engine.adapters.github_tree import reading as folder_reading
from hearth.engine.content import content_units, readable_text
from hearth.engine.detect.consent_dialog import has_page_body, without_consent
from hearth.engine.detect.form_checks import has_email_code_form, visitor_check_prompt
from hearth.engine.detect.verdict import detect, unreadable_body
from hearth.engine.document.empty_app import WARNING as EMPTY_APP
from hearth.engine.document.empty_app import empty_app
from hearth.engine.document.empty_article import unrendered_article
from hearth.engine.document.snapshot_reading import SnapshotReading, reading_warnings
from hearth.engine.extract.content_images import content_images
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.doc_stats import stats as stats  # noqa: PLC0414 - preserve the reader API
from hearth.engine.extract.document_link import document_link
from hearth.engine.extract.hidden_text import (
    SOURCE_META,
    enough,
    prose_units,
    readings,
    reveals_enough,
)
from hearth.engine.extract.hidden_text import (
    WARNING as HIDDEN_TEXT,
)
from hearth.engine.extract.markdown import page_markdown
from hearth.engine.extract.page_dates import page_dates
from hearth.engine.extract.place.facts import place_reading
from hearth.engine.extract.place.own import own_place_page, withhold_own_place
from hearth.engine.extract.posting.board_line import WARNING as BOARD_LIST
from hearth.engine.extract.posting.board_line import board_line
from hearth.engine.extract.posting.facts import WARNING as POSTING_EXPIRED
from hearth.engine.extract.posting.facts import posting_reading
from hearth.engine.extract.product.fulfillment import location_line
from hearth.engine.extract.product.reading import literal, product_reading
from hearth.engine.extract.visible_dates import visible_dates
from hearth.engine.extract.wait_notice import THIN_WORDS, asks_to_wait
from hearth.engine.snapshot.page import Node, PageSnapshot, walk
from hearth.models import Diagnostics, Document, ScrapeOptions
from hearth.registry import rewrite
from hearth.temporal_projection import with_main_dates
from hearth.text.links import clean_url


def metadata(snapshot: PageSnapshot) -> dict[str, str]:
    meta: dict[str, str] = {}
    names = {
        "description": "description",
        "og:description": "description",
        "author": "author",
        "og:site_name": "site_name",
        "og:locale": "lang",
    }
    for node in walk(snapshot.root):
        if node.tag == "html" and node.attrs.get("lang"):
            meta["lang"] = node.attrs["lang"]
        if node.tag == "meta":
            name = node.attrs.get("name", node.attrs.get("property", "")).lower()
            if name in names and node.attrs.get("content"):
                meta.setdefault(names[name], node.attrs["content"])
        if node.tag == "link" and node.attrs.get("rel") == "canonical":
            url = clean_url(node.attrs.get("href", ""), snapshot.final_url)
            if url:
                meta["canonical"] = url
    urls = (snapshot.url, snapshot.final_url, meta.get("canonical", ""))
    dates = page_dates(snapshot.root, snapshot.headers, snapshot.captured_at, urls)
    return meta | dates.meta() | visible_dates(snapshot)


def _own_title(snapshot: PageSnapshot) -> str:
    for node in walk(snapshot.root):
        if node.tag == "meta" and node.attrs.get("property", "").lower() == "og:title":
            return " ".join(node.attrs.get("content", "").split())
    return ""


def _login_evidence(snapshot: PageSnapshot, nodes: tuple[Node, ...]) -> str | None:
    headers = snapshot.headers
    if snapshot.http_status not in {200, 401} or "www-authenticate" in headers:
        return None
    if "retry-after" in headers or any(
        key.startswith(("x-ratelimit-", "ratelimit-", "x-rate-limit-"))
        and key.endswith("remaining")
        and value.strip() == "0"
        for key, value in headers.items()
    ):
        return None
    if any(
        node.tag == "input" and node.attrs.get("type", "").lower() == "password" for node in nodes
    ):
        return "password_form"
    if snapshot.http_status == 401 and snapshot.title.lower().startswith(
        ("log in", "login", "sign in")
    ):
        return "http_401"
    if snapshot.http_status == 200 and has_email_code_form(snapshot):
        return "email_code_form"
    return None


def _prepare(
    snapshot: PageSnapshot, options: ScrapeOptions, include_selections: bool
) -> SnapshotReading:
    # Before every reader below: a shop page's own choice of the reader's store or ZIP.
    snapshot, withheld = _without_own_place(snapshot)
    page = _reading(snapshot, options, include_selections, withheld)
    # A page that shows little compared with its noscript or what a script would show may
    # hold its text there (hidden_text.py). Detection has run on what is shown and keeps its
    # status: only an `ok` reading is tried again, and the new text must pass detection too.
    if page.verdict.status != "ok":
        return page
    says = page.words - page.result.series_words
    for hidden in readings(snapshot):
        if not reveals_enough(says, hidden.words):
            continue
        second = _reading(hidden.snapshot, options, include_selections, withheld)
        prose = prose_units(second.result.tree.root) - prose_units(page.result.tree.root)
        if second.verdict.status == "ok" and enough(says, second.words, prose):
            marked = (*second.result.warnings, HIDDEN_TEXT)
            return replace(
                second,
                result=replace(second.result, warnings=marked),
                hidden_source=hidden.source,
            )
    return page


def _reading(
    snapshot: PageSnapshot, options: ScrapeOptions, include_selections: bool, withheld: int
) -> SnapshotReading:
    nodes = tuple(walk(snapshot.root))
    cleaned = without_consent(snapshot, nodes)
    had_dialog = cleaned is not snapshot
    if had_dialog:
        snapshot = cleaned
        nodes = tuple(walk(snapshot.root))
    visible = " ".join(n.text for n in nodes if n.rect is not None)
    markers = " ".join(" ".join(n.attrs.values()) for n in nodes)
    result = distill(
        snapshot,
        options.mode,
        include_images=options.include_images,
        include_selections=include_selections,
    )
    readable = readable_text(result.tree.root)
    read = content_units(readable)
    # A copy left out of the reading was still on the page (repeated_blocks.Repeats).
    shown = read + result.dropped_words
    prompt = visitor_check_prompt(snapshot, visible)
    verdict = detect(
        snapshot.http_status,
        snapshot.headers,
        snapshot.final_url,
        snapshot.title,
        visible,
        markers,
        shown,
        rendered=True,
        content=readable,
        button_prompt=prompt,
        consent_only=not has_page_body(result.tree.root) if had_dialog else None,
        requested_url=snapshot.url,
        snapshot=snapshot,
    )
    if (
        verdict.status == "ok"
        and not options.screenshots
        and "distill_low_confidence" in result.warnings
    ):
        verdict = unrendered_article(snapshot, result.tree.root, shown) or verdict
    return SnapshotReading(
        snapshot, nodes, visible, result, readable, read, prompt, withheld, verdict
    )


def _without_own_place(snapshot: PageSnapshot) -> tuple[PageSnapshot, int]:
    root, withheld = withhold_own_place(snapshot.root, snapshot.final_url)
    return (replace(snapshot, root=root) if withheld else snapshot), withheld


def _short_page_notes(
    markdown: str, url: str, words: int, warnings: tuple[str, ...]
) -> tuple[dict[str, str], tuple[str, ...]]:
    """What a short page says about where its text is: a link to the document, or "wait"."""
    meta: dict[str, str] = {}
    if link := document_link(markdown, url, words):
        # The page holds a summary and offers the document by link (document_link.py).
        meta["document_link"] = link
        warnings += ("document_link",)
    if words < THIN_WORDS and asks_to_wait(markdown):
        # The page asks the reader to wait for its text (wait_notice.py): "thin" would mislead.
        warnings = (*(w for w in warnings if w != "thin_content"), "still_loading")
    return meta, warnings


def from_snapshot(
    snapshot: PageSnapshot,
    options: ScrapeOptions,
    settle_ms: int | None = None,
    *,
    product_root: Node | None = None,
    page_hooks: bool = False,
    include_selections: bool = True,
) -> Document:
    """A captured page's document, from Rust when that read is on and knows the page (core.py)."""

    def in_rust() -> Document | None:
        if reason := _python_only(snapshot, product_root, page_hooks):
            core.leave(reason)
            return None
        return _in_rust(snapshot, options, settle_ms, include_selections)

    def in_python() -> Document:
        return read_in_python(
            snapshot,
            options,
            settle_ms,
            product_root=product_root,
            page_hooks=page_hooks,
            include_selections=include_selections,
        )

    return core.either(in_rust, in_python)


def _python_only(snapshot: PageSnapshot, product_root: Node | None, page_hooks: bool) -> str | None:
    """Why a captured page cannot be handed to Rust: what the call holds beside Chrome's reply."""
    if snapshot.steps is None:
        return "a tree without Chrome's reply"
    if snapshot.steps.root is not snapshot.root:
        return "a tree changed after its capture"
    if product_root is not None:
        return "a product page of the connected browser"
    if page_hooks:
        # A hook that owns the page rewrites the document in the middle of the read, from Python's
        # tree.
        blank = Document(
            url=snapshot.url,
            final_url=snapshot.final_url,
            status="ok",
            fetched_at=snapshot.captured_at,
        )
        if rewrite(blank, snapshot) is not blank:
            return "a page with a hook"
    return None


def _in_rust(
    snapshot: PageSnapshot, options: ScrapeOptions, settle_ms: int | None, include_selections: bool
) -> Document | None:
    assert snapshot.steps is not None
    head = {
        "url": snapshot.url,
        "final_url": snapshot.final_url,
        "status": snapshot.http_status,
        "headers": dict(snapshot.headers),
        "title": snapshot.title,
        "viewport": snapshot.viewport,
        "diagrams": dict(snapshot.diagrams),
        "number_warnings": snapshot.number_warnings,
        **snapshot.steps.head(),
        **core.asked(options, settle_ms, include_selections=include_selections),
    }
    return core.read("read_capture", head, snapshot.steps.parts(), snapshot.captured_at)


def read_in_python(
    snapshot: PageSnapshot,
    options: ScrapeOptions,
    settle_ms: int | None = None,
    *,
    product_root: Node | None = None,
    page_hooks: bool = False,
    include_selections: bool = True,
) -> Document:
    def read(view: ScrapeOptions) -> Document:
        page = _prepare(snapshot, view, include_selections)
        document = _read_snapshot(page, view, settle_ms)
        if not document.ok:
            return document
        return _finish_snapshot(document, page, view, product_root, page_hooks)

    document = read(options)
    if options.mode == "full" and document.ok:
        return with_main_dates(document, read(options.model_copy(update={"mode": "main"})))
    return document


def _read_snapshot(
    page: SnapshotReading, options: ScrapeOptions, settle_ms: int | None
) -> Document:
    snapshot, verdict, result = page.snapshot, page.verdict, page.result
    if verdict.block and verdict.block.kind in {"home_redirect", "error_redirect"}:
        return Document(
            url=snapshot.url,
            final_url=snapshot.final_url,
            status=verdict.status,
            block=verdict.block,
            http_status=snapshot.http_status,
            fetched_at=snapshot.captured_at,
        )
    meta = metadata(snapshot)
    if page.hidden_source:
        meta[SOURCE_META] = page.hidden_source
    markdown, unfilled = page_markdown(result.tree, options, language=meta.get("lang", ""))
    images = content_images(result.tree, page.words) if verdict.status == "ok" else None
    if images:
        meta.update(images[1])
    words = page.words if verdict.status == "ok" else 0
    warnings = reading_warnings(page, markdown, unfilled, images[0] if images else None)
    if page.prompt and verdict.block and verdict.block.kind == "waf_generic":
        meta["check_prompt"] = page.prompt
    title, markdown, words, extra = _document_content(page, options, markdown, words)
    meta |= extra
    if verdict.status == "ok":
        extra, warnings = _short_page_notes(markdown, snapshot.final_url, words, warnings)
        meta |= extra
    return Document(
        url=snapshot.url,
        final_url=snapshot.final_url,
        status=verdict.status,
        block=verdict.block,
        title=title or None,
        http_status=snapshot.http_status,
        markdown=markdown,
        links=result.links,
        meta=meta,
        stats=stats(markdown, result.links).model_copy(update={"words": words}),
        fetched_at=snapshot.captured_at,
        diagnostics=Diagnostics(
            settle_ms=settle_ms,
            main_confidence=result.main_confidence,
            removed_blocks=result.removed_blocks,
            warnings=warnings,
        ),
    )


def _document_content(
    page: SnapshotReading,
    options: ScrapeOptions,
    markdown: str,
    words: int,
) -> tuple[str, str, int, dict[str, str]]:
    snapshot, result, verdict = page.snapshot, page.result, page.verdict
    meta: dict[str, str] = {}
    title = snapshot.title
    if result.appended_pages and (own := _own_title(snapshot)):
        # The appended pages moved the title to the last of them; the page's own stays in
        # its Open Graph title (news-techcrunch-k8s).
        title = own
    if verdict.status != "ok":
        markdown = ""
    elif options.mode == "main" and (
        repository := repository_reading(snapshot, result.tree, options)
        or folder_reading(snapshot, result.tree, options)
    ):
        # A repository homepage: facts, README and top-level names (github_repo.py); a
        # folder: its names and README (github_tree.py).
        markdown, words = repository.markdown, content_units(repository.markdown)
        meta |= repository.meta
    if verdict.status == "login_wall" and (evidence := _login_evidence(snapshot, page.nodes)):
        meta["login_evidence"] = evidence
    return title, markdown, words, meta


def _finish_snapshot(
    document: Document,
    page: SnapshotReading,
    options: ScrapeOptions,
    product_root: Node | None,
    page_hooks: bool,
) -> Document:
    snapshot = page.snapshot
    if page_hooks:
        # A registered page hook rewrites a page it owns (the priced-offer kinds' travel pages).
        document = rewrite(document, snapshot)
    product_snapshot = (
        replace(snapshot, root=product_root) if product_root is not None else snapshot
    )
    document = with_empty_app(
        with_product_facts(document, product_snapshot, known_product=product_root is not None),
        snapshot,
    )
    if not options.screenshots and (
        block := unreadable_body(document, page.visible, page.readable)
    ):
        return document.model_copy(
            update={
                "status": "error",
                "block": block,
                "diagnostics": document.diagnostics.model_copy(
                    update={
                        "warnings": tuple(
                            w for w in document.diagnostics.warnings if w != "thin_content"
                        )
                    }
                ),
                "markdown": "",
                "stats": stats("", document.links),
            }
        )
    return document


def with_empty_app(document: Document, snapshot: PageSnapshot) -> Document:
    """A locator or map app read before any search says so first (empty_app.py); so does a
    job board's front page whose list is not in the text read (job_board_line.py)."""
    if not document.ok:
        return document
    if app := empty_app(snapshot, document.markdown, document.stats.words):
        line, warning = app.line, EMPTY_APP
    elif board := board_line(snapshot.final_url, document.markdown):
        line, warning = board, BOARD_LIST
    else:
        return document
    markdown = f"{line}\n\n{document.markdown}" if document.markdown else line
    warnings = (*document.diagnostics.warnings, warning)
    return document.model_copy(
        update={
            "markdown": markdown,
            "stats": document.stats.model_copy(update={"chars": len(markdown)}),
            "diagnostics": document.diagnostics.model_copy(update={"warnings": warnings}),
        }
    )


def with_product_facts(
    document: Document, snapshot: PageSnapshot, *, known_product: bool = False
) -> Document:
    url = snapshot.final_url
    if (layout := public_shop(url)) and public_listing(url, layout):
        if place := location_line(snapshot.root, layout):
            markdown = f"**Location** {literal(place)}\n\n" + document.markdown
            return document.model_copy(
                update={"markdown": markdown, "stats": stats(markdown, document.links)}
            )
        return document
    if (
        product := product_reading(snapshot, known_product=known_product, text=document.markdown)
    ) is None:
        if (posting := _with_posting_facts(document, snapshot)) is not None:
            return posting
        # A shop's own page names its chosen store in place data: never the reader's facts.
        return document if own_place_page(url) else _with_place_facts(document, snapshot)
    markdown = product.prefix + ("\n\n" + document.markdown if document.markdown else "")
    return document.model_copy(
        update={
            "markdown": markdown,
            "stats": document.stats.model_copy(
                update={
                    "words": document.stats.words + content_units(product.prefix),
                    "chars": len(markdown),
                }
            ),
            "meta": {**document.meta, "product_source": product.source},
            "diagnostics": document.diagnostics.model_copy(
                update={"warnings": (*document.diagnostics.warnings, *product.warnings)}
            ),
        }
    )


def _with_posting_facts(document: Document, snapshot: PageSnapshot) -> Document | None:
    """A single job posting starts with its own facts (posting_facts.py)."""
    if (posting := posting_reading(snapshot)) is None:
        return None
    markdown = posting.prefix + ("\n\n" + document.markdown if document.markdown else "")
    warnings = document.diagnostics.warnings + ((POSTING_EXPIRED,) if posting.expired else ())
    meta = {**document.meta, "posting_source": posting.source}
    if posting.expired:
        meta["posting_expired"] = posting.expired
    return document.model_copy(
        update={
            "markdown": markdown,
            "stats": document.stats.model_copy(
                update={
                    "words": document.stats.words + content_units(posting.prefix),
                    "chars": len(markdown),
                }
            ),
            "meta": meta,
            "diagnostics": document.diagnostics.model_copy(update={"warnings": warnings}),
        }
    )


def _with_place_facts(document: Document, snapshot: PageSnapshot) -> Document:
    """A business or place page starts with its own facts (place_facts.py)."""
    if (place := place_reading(snapshot)) is None:
        return document
    markdown = place.prefix + ("\n\n" + document.markdown if document.markdown else "")
    return document.model_copy(
        update={
            "markdown": markdown,
            "stats": document.stats.model_copy(
                update={
                    "words": document.stats.words + content_units(place.prefix),
                    "chars": len(markdown),
                }
            ),
            "meta": {**document.meta, "place_source": place.source},
        }
    )
