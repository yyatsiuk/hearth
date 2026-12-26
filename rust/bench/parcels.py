"""The cut: which parcel owns each module of the page read, and the items that several parcels
need.

`core` and `shared` are the joint pieces: they are ported before any parcel starts and belong to
nobody afterwards. `join` puts the stages together. Every other name is a parcel with one Rust
file, core/src/parcels/NAME.rs.
"""

from __future__ import annotations

E, X, T = "engine.", "engine.extract.", "text."
PARCELS: dict[str, tuple[str, tuple[str, ...]]] = {
    # name: (what it does, modules)
    "core": (
        "tree, text, links, page values",
        (
            E + "content",
            E + "snapshot.dom",
            E + "snapshot.collapsed_tables",
            T + "links",
            T + "urls",
            T + "markdown_cells",
            X + "text_leaf",
            X + "page_share",
            "output.warning_text",
            "config.connected_browser.catalog",
            "config.connected_browser.identity_markers",
        ),
    ),
    "tree": (
        "bytes or a Chrome capture to the page tree",
        (
            E + "http_first.extract",
            E + "http_first.cell_variants",
            E + "snapshot.page",
            E + "snapshot.frames",
            E + "snapshot.deferred",
            E + "snapshot.articles",
            E + "snapshot.selection_values",
        ),
    ),
    "visible": (
        "what is shown: hidden parts, controls, drawn tables",
        (
            X + "drawn_math",
            X + "drawn_tables",
            X + "button_dates",
            X + "content_buttons",
            X + "odometer",
            X + "result_cards",
            X + "place.open_times",
            X + "place.schedule_rows",
            X + "widget_chrome",
        ),
    ),
    "panels": (
        "tabs and collapsed panels",
        (
            X + "collapsed_panels",
            X + "unread_tabs",
            X + "served_tabs",
            X + "react_stream",
            X + "widgets",
            X + "product.disclosures",
        ),
    ),
    "chrome": (
        "page furniture, story lists, choice of the main part",
        (
            X + "main_table",
            X + "edge_tables",
            X + "fact_boxes",
            X + "appended_pages",
            X + "story_lists",
            X + "side_lists",
            X + "outside_main",
        ),
    ),
    "article": (
        "what surrounds an article",
        (
            X + "page_chrome",
            X + "article_chrome",
            X + "article_tail",
            X + "promoted_links",
            X + "page_controls",
            X + "article_body",
        ),
    ),
    "repeats": (
        "the worked example: repeated blocks, gallery captions",
        (X + "repeated_blocks", X + "gallery_captions"),
    ),
    "options": (
        "product choices, prices in the tree, selected state",
        (
            X + "product.options",
            X + "product.price",
            X + "selection.controls",
            X + "selection.items",
            X + "selection.selected",
            X + "selection.disclosure",
        ),
    ),
    "grids": (
        "product grids, summaries, duplicate blocks, product data",
        (
            X + "product.grids",
            X + "product.sections",
            X + "product.summaries",
            X + "duplicate_blocks",
            X + "product.data",
            X + "product.text_price",
        ),
    ),
    "code": (
        "code blocks, their lines and languages",
        (X + "code.blocks", X + "code.lines", X + "code.diff", X + "code.fields", X + "data_dumps"),
    ),
    "content": (
        "the kept tree to content nodes: spacing, headings, key-value rows, links",
        (
            X + "key_value_rows",
            X + "markdown_headings",
            X + "inline_text",
            X + "time_dates",
            X + "statute_headings",
            T + "statute",
            T + "match_text",
            X + "time_text",
        ),
    ),
    "tex": (
        "mathematics, superscripts, typography",
        (
            X + "mathml_tex",
            X + "markdown_math",
            X + "markdown_tex",
            X + "markdown_scripts",
            X + "markdown_typography",
        ),
    ),
    "markdown": (
        "content nodes to Markdown",
        (
            X + "markdown",
            X + "markdown_tables",
            X + "image_alts",
            X + "twin_links",
            X + "list_entries",
            X + "list_numbers",
            X + "table_entries",
            X + "value_slots",
            X + "definition_headings",
            T + "reference_names",
            T + "ordinals",
            E + "table.columns",
        ),
    ),
    "verdict": (
        "is this page readable: walls, errors, checks",
        (
            E + "detect.constants",
            E + "detect.facts",
            E + "detect.landing",
            E + "detect.region_restricted",
            E + "detect.script_required",
            E + "detect.unauthorized",
            E + "detect.verdict",
            "policy.throttle",
            "policy.host_pause",
            E + "detect.check_page",
            E + "detect.login_teaser",
            E + "detect.refusal",
        ),
    ),
    "signs": (
        "signs of forms, checks, subscriptions, empty pages",
        (
            E + "detect.form_checks",
            E + "detect.subscription",
            E + "detect.verification_widget",
            "output.abstract_preview",
            E + "detect.consent_dialog",
            "output.withheld_content",
            X + "wait_notice",
            E + "document.empty_app",
            E + "document.empty_article",
            X + "document_link",
            "output.sections",
        ),
    ),
    "dates": (
        "dates a page states about itself",
        (
            X + "page_dates",
            X + "visible_dates",
            T + "dates",
            "temporal",
            "temporal_projection",
            T + "period_text",
            X + "article_time",
        ),
    ),
    "datelines": (
        "which visible date is the article's own",
        (T + "page_date_context", T + "article_datelines"),
    ),
    "place": (
        "facts of a business or place",
        (
            X + "place.closures",
            X + "place.facts",
            X + "place.fields",
            X + "place.hours",
            X + "place.hours_text",
            X + "place.micro",
            X + "place.own",
            X + "place.own_words",
            X + "place.text",
            X + "place.types",
            X + "structured_data",
        ),
    ),
    "posting": (
        "job postings and GitHub pages",
        (
            X + "posting.data",
            X + "posting.facts",
            X + "posting.panel",
            X + "posting.text",
            X + "posting.board_line",
            E + "adapters.github_page",
            E + "adapters.github_repo",
            E + "adapters.github_tree",
            E + "html",
        ),
    ),
    "shop": (
        "facts of a product",
        (
            X + "product.fulfillment",
            X + "product.reading",
            X + "product.shop_item",
            E + "archive.wayback",
            "origin",
        ),
    ),
    "notes": (
        "hidden text, completeness, images, tables drawn as pictures",
        (
            X + "hidden_text",
            X + "page_completeness",
            X + "content_images",
            E + "table.coverage",
            X + "doc_stats",
        ),
    ),
    "join": (
        "the order of the stages and the reply",
        (
            E + "document.assemble",
            E + "document.snapshot_reading",
            X + "distiller",
            "models",
            "registry",
            "reply_memo",
        ),
    ),
}
# Items that live in another parcel than their module.
MOVED: dict[str, str] = {
    "visible": f"""{X}distiller _DROP _details_rendered _DIAGRAM_MIN _DIAGRAM_LABELS
        _SVG_NON_RENDERING _drawn_text _diagram _HEADING_TAGS _disclosure _VisibleContext _opening
        _ROOT_CONTEXT _child_context _visible_tree _visible_children""",
    "chrome": f"""{X}distiller _RUNS_ON _TITLE_BLOCK_MAX _LANDMARKS _HINT _CONSENT
        _CONTAINS _aside_bounds _resource_name _document_resources _hints _holds_main _Around
        _NOWHERE _under_title _NOTICE_MAX _cookie_notice _CELL_HEIGHT _frozen_cell _boilerplate
        _principal_container
        _content_flow _Flow _reading_flow _prune_chrome _separate _select_main
        _non_heading_text _deduplicate_details""",
    "content": f"{X}distiller _BLOCKS _text_content _content _base _links",
    "core": f"{E}snapshot.page Rect SubtreeStats _EMPTY_MAP Node walk subtree_stats PageSnapshot",
    "datelines": f"{T}period_text _YearFirst _DATELINE_END LabelledPeriods",
    "join": f"{X}markdown _emit page_markdown to_markdown",
}
# Small items that two or more parcels call, with what they need themselves (at most 50 lines each
# way down).
SHARED: dict[str, str] = {
    "engine.archive.wayback": """Snapshot _ARCHIVE _ARCHIVE_URL _STAMP snapshot_of""",
    "engine.detect.constants": """TEASER_UNITS""",
    "engine.detect.subscription": """SKIP_TAGS skipped""",
    "engine.detect.verdict": """LOADING_TEXT Verdict""",
    "engine.extract.article_body": """
        _ARTICLE_TYPES _BODY_NAME _OPENING _PARTS _called _site_part
        declares_article element_names is_archive is_article_body site_names
    """,
    "engine.extract.code.diff": """_CODE_HEADING_CLASSES is_code_heading is_section_list""",
    "engine.extract.code.fields": """
        _BRUSH_CLASS _EDITOR_ANCESTOR_CLASSES _LANG_CLASS _SH_OPTIONS is_editor_ancestor
        language_from_attrs promote_contenteditable
    """,
    "engine.extract.collapsed_panels": """
        Panels _CHROME _FURNITURE _NAVBOX _ROLES _chrome _missing_names is_furniture
    """,
    "engine.extract.drawn_tables": """
        _CELL_ROLES _GRID _INLINE_NONE _parts header_row indexed_window_row is_cell is_row is_table
        own_hidden row_cells table_rows
    """,
    "engine.extract.inline_text": """BLOCK_TAGS _BLOCK_NAMES""",
    "engine.extract.markdown_headings": """_page_address document_page""",
    "engine.extract.markdown_math": """
        _EQUATION_TABLES _NUMBER inline_math is_equation_table is_math_node
    """,
    "engine.extract.markdown_scripts": """ScriptDelimiter""",
    "engine.extract.page_completeness": """
        _AFTER_COLLECTION _BEFORE_COLLECTION _CHROME _COLLECTION _COUNT _MARGIN_ROLES _MARGIN_TAGS
        _SCOPE promises_text visible
    """,
    "engine.extract.place.own_words": """MARKERS OWN_PLACE OWN_STORE SAVED_PLACE has_marker""",
    "engine.extract.product.data": """_property elements micro_item objects scalar""",
    "engine.extract.product.price": """Price _MONEY _NUMBER declared_money different money""",
    "engine.extract.product.reading": """literal""",
    "engine.extract.product.text_price": """
        Amount _AFTER _BEFORE _ISO _MONEY _NUMBER _OWN_TEXT _PER _UNIT _elements amounts
        main_heading shows_price
    """,
    "engine.extract.repeated_blocks": """Repeats""",
    "engine.extract.result_cards": """CARD_ITEM CARD_LIST""",
    "engine.extract.selection.controls": """hidden role visible""",
    "engine.extract.story_lists": """
        _BODY_MIN _COMMENTS _INLINE _PROSE_MIN _is_inline _may_contain_replies _prose _run_prose
        _same_site _site _title prose_chars
    """,
    "engine.extract.structured_data": """
        _LD_CAP _LD_DEPTH ld_documents ld_items log schema_types
    """,
    "engine.extract.time_text": """_DATE_FREE date_free""",
    "engine.extract.widgets": """
        DATA_KEYS HEADINGS INLINE LABELS REGIONS Texts WIDGET_LIMIT _CAMEL clean index marked values
        worded words
    """,
    "engine.snapshot.page": """_NodeData _SnapshotData _node_data _stored_tree""",
    "engine.snapshot.selection_values": """
        _CAMEL_CASE _DATES _DATE_PART _DATE_RANGE _PRIVATE _TOKEN _TRAVEL_TEXT input_kind
        input_value private_field scoped_input short_text
    """,
    "output.sections": """_FENCE _fence_after fence_after_line""",
    "text.dates": """EARLIEST_YEAR When _MONTH_NAMES month_number""",
    "text.ordinals": """_HYPHENS _NUMBER _ORDINAL _ROMAN _ROMANCE _RUSSIAN plain_ordinal""",
    "text.page_date_context": """
        UPDATE_LABEL _DESTINATION _FENCE _NONEMPTY _SECTION article_heading byline_author
        navigation_sections prose_lines
    """,
    "text.period_text": """DATE DAY MONTH Period StatedPeriod YEAR chronological""",
}
_MODULES = {module: name for name, (_, modules) in PARCELS.items() for module in modules}
_ITEMS = {
    **{f"{module}:{item}": "shared" for module, items in SHARED.items() for item in items.split()},
    **{f"{row.split()[0]}:{item}": name for name, row in MOVED.items() for item in row.split()[1:]},
}


def parcel(key: str) -> str:
    """The parcel of `hearth.module:item`."""
    short = key.removeprefix("hearth.")
    return _ITEMS.get(short) or _MODULES.get(short.split(":")[0], "?")


def rust_function(key: str) -> str:
    """The name the bench and the Rust `call` use: "gallery_captions.prune_gallery_captions"."""
    module, item = key.removeprefix("hearth.").split(":")
    return module.removeprefix(X).removeprefix(E).replace(".", "_") + "." + item.lstrip("_")
