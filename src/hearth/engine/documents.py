"""Build the public result from extraction values."""

import re
from dataclasses import replace

from hearth.connected_browser.catalog import public_listing, public_shop
from hearth.engine.abstract_preview import abstract_warnings
from hearth.engine.consent_dialog import has_page_body, without_consent
from hearth.engine.content import content_units, readable_text
from hearth.engine.content_images import content_images
from hearth.engine.detect import detect, unreadable_body
from hearth.engine.distill import distill
from hearth.engine.empty_app import WARNING as EMPTY_APP
from hearth.engine.empty_app import empty_app
from hearth.engine.empty_article import unrendered_article
from hearth.engine.form_checks import has_email_code_form, visitor_check_prompt
from hearth.engine.github_repo import reading as repository_reading
from hearth.engine.github_tree import reading as folder_reading
from hearth.engine.job_board_line import WARNING as BOARD_LIST
from hearth.engine.job_board_line import board_line
from hearth.engine.markdown import page_markdown
from hearth.engine.own_place import WARNING as OWN_PLACE
from hearth.engine.own_place import own_place_page, withhold_own_place
from hearth.engine.page_completeness import INCOMPLETE, missing_content
from hearth.engine.page_dates import page_dates
from hearth.engine.place_facts import place_reading
from hearth.engine.posting_facts import WARNING as POSTING_EXPIRED
from hearth.engine.posting_facts import posting_reading
from hearth.engine.products import literal, product_reading
from hearth.engine.shop_fulfillment import location_line
from hearth.engine.snapshot import Node, PageSnapshot, walk
from hearth.engine.table_coverage import drawing_warnings
from hearth.engine.urls import clean_url
from hearth.models import Diagnostics, DocStats, Document, ScrapeOptions
from hearth.registry import rewrite
from hearth.warning_text import UNFILLED_VALUES


def stats(markdown: str, links: tuple[str, ...] = ()) -> DocStats:
    return DocStats(
        words=content_units(markdown),
        chars=len(markdown),
        links=len(links),
        headings=len(re.findall(r"^#{1,6} ", markdown, re.M)),
        code_blocks=len(re.findall(r"^`{3,}[^`\n]*$", markdown, re.M)) // 2,
        tables=len(re.findall(r"^\|(?:\s*:?-+:?\s*\|)+\s*$", markdown, re.M)),
    )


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
    return meta | dates.meta()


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


def from_snapshot(
    snapshot: PageSnapshot,
    options: ScrapeOptions,
    settle_ms: int | None = None,
    *,
    product_root: Node | None = None,
    page_hooks: bool = False,
    include_selections: bool = True,
) -> Document:
    # Before every reader below: a shop page's own choice of the reader's store or ZIP.
    snapshot, withheld = _without_own_place(snapshot)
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
    prompt = visitor_check_prompt(snapshot, visible)
    verdict = detect(
        snapshot.http_status,
        snapshot.headers,
        snapshot.final_url,
        snapshot.title,
        visible,
        markers,
        read,
        rendered=True,
        content=readable,
        button_prompt=prompt,
        consent_only=not has_page_body(result.tree.root) if had_dialog else None,
        requested_url=snapshot.url,
        snapshot=snapshot,
    )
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
    markdown, unfilled = page_markdown(result.tree, options, language=meta.get("lang", ""))
    if (
        verdict.status == "ok"
        and not options.screenshots
        and "distill_low_confidence" in result.warnings
    ):
        verdict = unrendered_article(snapshot, result.tree.root, read) or verdict
    images = content_images(result.tree, read) if verdict.status == "ok" else None
    if images:
        meta.update(images[1])
    words = read if verdict.status == "ok" else 0
    missing = missing_content(snapshot.root, readable) if verdict.status == "ok" else None
    warnings = tuple(
        dict.fromkeys(
            (drawing_warnings(snapshot.root, snapshot.final_url) if verdict.status == "ok" else ())
            + ((INCOMPLETE + missing,) if missing else ())
            + ((images[0],) if images else ())
            + ((UNFILLED_VALUES,) if verdict.status == "ok" and unfilled else ())
            + tuple(INCOMPLETE + warning for warning in snapshot.number_warnings)
            + result.warnings
            + verdict.warnings
            + (abstract_warnings(markdown) if verdict.status == "ok" else ())
            + (("thin_content",) if verdict.status == "ok" and words < 50 else ())
            + ((f"{OWN_PLACE}:{withheld}",) if withheld else ())
        )
    )
    if prompt and verdict.block and verdict.block.kind == "waf_generic":
        meta["check_prompt"] = prompt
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
    if verdict.status == "login_wall" and (evidence := _login_evidence(snapshot, nodes)):
        meta["login_evidence"] = evidence
    document = Document(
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
    if not document.ok:
        return document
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
    if not options.screenshots and (block := unreadable_body(document, visible, readable)):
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


def _without_own_place(snapshot: PageSnapshot) -> tuple[PageSnapshot, int]:
    root, withheld = withhold_own_place(snapshot.root, snapshot.final_url)
    return (replace(snapshot, root=root) if withheld else snapshot), withheld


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
