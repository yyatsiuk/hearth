"""The pages of a PDF that one scrape was asked to show as pictures.

The request travels with the call, outside the wire models: the PDF reader leaves the bytes it
read, the reply says which pages it shows, and the daemon draws those once the text is ready.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from hearth.raw_resource import RawResource


@dataclass(slots=True)
class PagePictures:
    first_page: int
    raw: RawResource | None = field(default=None, repr=False)
    pages: tuple[int, ...] = ()  # Pages the reply shows, those that matter most first.


asked_pictures: ContextVar[PagePictures | None] = ContextVar("hearth_page_pictures", default=None)


@contextmanager
def picturing(asked: PagePictures | None) -> Iterator[None]:
    token = asked_pictures.set(asked)
    try:
        yield
    finally:
        asked_pictures.reset(token)
