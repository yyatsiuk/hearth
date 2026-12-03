"""What a focused reply shows when nothing matched, and what it leaves out when something did."""

import re
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block, Heading, without_captions
from hearth.answers.passages.spelling import grouped_digits
from hearth.engine.content import word_count
from hearth.output.sections import fence_after_line
from hearth.text.match_text import LINK_TARGET, compatible

MAP_CHARS = 1500
_FIRST_LINE = 120
_SENTENCE = re.compile(r"(?<=[.!?])\s")
_MARKDOWN_IMAGE = re.compile(r"!\[[^\]\n]*\]\([^)\n]*\)")
_EMPTY_LINK = re.compile(r"\[\s*\]\([^)\n]*\)")
_LIST_MARK = re.compile(r"^\s*(?:[-+*]|\d{1,9}[.)])\s*")
_IMAGES_ASKED = re.compile(
    r"\b(?:images?|photos?|pictures?|screenshots?|logos?|thumbnails?)\b", re.I
)
_EDIT = re.compile(r"^\[(?:edit|編集|编辑|編輯|편집)\]", re.I)
_CONTROL = re.compile(
    r"\[\s*\](?:\s*\d+\s*(?:languages?|個の言語版|種語言|种语言|개 언어))?",
    re.I,
)


def _preview_line(line: str) -> str:
    text = line.strip()
    if _CONTROL.fullmatch(text):
        return ""
    if edit := _EDIT.match(text):
        target = LINK_TARGET.match(text, edit.end() - 1)
        rest = text[target.end() if target else edit.end() :].strip()
        if not rest or rest.startswith("["):
            return rest
    return text


def _first_line(block: Block) -> str:
    # A wiki puts a section-edit link in its own paragraph, before the first sentence.
    text = next((s for line in block.text.splitlines() if (s := _preview_line(line))), "")
    text = " ".join(text.split())
    if len(text) <= _FIRST_LINE:
        return text
    if (end := _SENTENCE.search(text, 0, _FIRST_LINE)) and end.start() >= 24:
        return text[: end.start()]
    end_at = text.rfind(" ", 0, _FIRST_LINE)
    return text[: end_at if end_at > 0 else _FIRST_LINE] + " …"


def page_map(page: Sequence[Block], limit: int) -> str:
    """Each heading with the first line under it, within `limit`; empty below two headings."""
    firsts: dict[int, str] = {}
    order: list[Heading] = []
    for block in page:
        for heading in block.path:
            if heading.table or heading.caption or heading.number in firsts:
                continue
            firsts[heading.number] = ""
            order.append(heading)
        first = (
            block.path
            and block.text
            and block.kind == "prose"
            and block.path[-1].number in firsts
            and not firsts[block.path[-1].number]
        )
        if first and (line := _first_line(block)):
            firsts[block.path[-1].number] = line
    if len(order) < 2:
        return ""
    parts: list[str] = []
    size = 0
    for heading in order:
        entry = heading.line + (f"\n\n{firsts[heading.number]}" if firsts[heading.number] else "")
        if size + len(entry) + 2 > limit:
            break
        parts.append(entry)
        size += len(entry) + 2
    return "\n\n".join(parts)


def asks_for_images(query: str) -> bool:
    return bool(_IMAGES_ASKED.search(query))


def _image_only(line: str) -> bool:
    if "Image: " not in line and "![" not in line:
        return False
    rest = _EMPTY_LINK.sub("", without_captions(_MARKDOWN_IMAGE.sub("", line)))
    return not _LIST_MARK.sub("", rest).strip(" []()")


def without_image_lines(text: str, keep: re.Pattern[str] | None = None) -> tuple[str, int]:
    """The text without lines that hold only images, and the number of words removed.

    A line matching `keep` stays: a caption that holds the word a short question names is
    where the page has it.
    """
    if "Image: " not in text and "![" not in text:
        return text, 0
    kept: list[str] = []
    removed = 0
    fence = None
    dropped = False
    for line in text.split("\n"):
        opened = fence
        fence = fence_after_line(fence, line)
        if (
            opened is None
            and fence is None
            and _image_only(line)
            and not (keep and keep.search(grouped_digits(compatible(line))))
        ):
            removed += word_count(line)
            dropped = True
            continue
        # The blank line that separated a dropped line goes with it.
        if dropped and not line.strip() and (not kept or not kept[-1].strip()):
            continue
        dropped = False
        kept.append(line)
    while kept and not kept[-1].strip() and not text.endswith("\n"):
        kept.pop()
    return "\n".join(kept), removed
