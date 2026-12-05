"""Keep the main article's date decision alongside its full-page extraction."""

from hearth.models import Document
from hearth.temporal import document_dates, page_timestamp
from hearth.text.period_text import encode_dates


# A full extraction includes navigation and footers. Cache only the decisions from the
# main view of that capture, including an empty result, alongside the full text.
def with_main_dates(full: Document, main: Document) -> Document:
    encoded = encode_dates(document_dates(main))
    meta = {**full.meta, "main_datelines": encoded}
    # The masthead can change whether a raw modification stamp can veto a window decision.
    modified = page_timestamp(main, "modified_time")
    if modified != page_timestamp(full, "modified_time"):
        meta["main_window_modified"] = modified.text if modified else ""
    return full.model_copy(update={"meta": meta})
