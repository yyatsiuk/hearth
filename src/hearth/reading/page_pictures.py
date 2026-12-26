"""The pages of a PDF that one scrape was asked to show as pictures, and a picture file it read.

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


@dataclass(slots=True)
class FilePicture:
    """The picture file one scrape read, as its reader drew it, for the reply to show."""

    body: bytes | None = field(default=None, repr=False)  # JPEG.
    width: int = 0
    height: int = 0
    url: str = ""
    storable: bool = True


file_picture: ContextVar[FilePicture | None] = ContextVar("hearth_file_picture", default=None)


@contextmanager
def holding(holder: FilePicture) -> Iterator[None]:
    token = file_picture.set(holder)
    try:
        yield
    finally:
        file_picture.reset(token)


@contextmanager
def picturing(asked: PagePictures | None) -> Iterator[None]:
    token = asked_pictures.set(asked)
    try:
        yield
    finally:
        asked_pictures.reset(token)
