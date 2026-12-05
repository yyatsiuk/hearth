"""Keep the main article's date decision alongside its full-page extraction."""

from hearth.models import Document
from hearth.temporal import document_dates
from hearth.text.period_text import encode_dates


# A full extraction includes navigation and footers. Cache only the decisions from the
# main view of that capture, including an empty result, alongside the full text.
def with_main_dates(full: Document, main: Document) -> Document:
    encoded = encode_dates(document_dates(main))
    return full.model_copy(update={"meta": {**full.meta, "main_datelines": encoded}})
