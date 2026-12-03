"""Recognise a publisher's access notice in the public article text already read."""

from importlib.resources import files

from hearth.output.sections import fence_after_line, sections, strip_links
from hearth.output.warning_text import ABSTRACT_PREVIEW


def _words(text: str) -> str:
    return " ".join(text.casefold().replace("*", "").split()).rstrip(".!")


_PHRASES = tuple(
    tuple(_words(field) for field in line.split("|"))
    for line in files("hearth.output")
    .joinpath("abstract_access_phrases.txt")
    .read_text("utf-8")
    .splitlines()
    if line and not line.startswith("#")
)


def _has_prose(body: str) -> bool:
    # Headings followed only by navigation, links or an illustration do not show an abstract.
    fence: str | None = None
    for line in body.splitlines():
        was_fenced = fence is not None
        fence = fence_after_line(fence, line)
        if was_fenced or fence or line.startswith(("[!", "!", ">", "|", "- ", "* ")):
            continue
        words = strip_links(line, keep_labels=False).split()
        if sum(any(ch.isalpha() for ch in word) for word in words) >= 3:
            return True
    return False


def abstract_warnings(markdown: str) -> tuple[str, ...]:
    """Pair the abstract's own prose with the publisher's visible reading instruction."""
    lowered = markdown.casefold()
    if not any(abstract in lowered for abstract, _, _ in _PHRASES):
        return ()
    headings = sections(markdown)
    abstracts: set[str] = set()
    for index, section in enumerate(headings):
        # A nested heading starts another section. Its body is not the abstract's own prose.
        end = headings[index + 1].start if index + 1 < len(headings) else len(markdown)
        title = _words(section.title)
        for abstract, heading, notice in _PHRASES:
            if title not in {abstract, heading}:
                continue
            body = markdown[section.start : end].partition("\n")[2].strip()
            if title == abstract and _has_prose(body):
                abstracts.add(abstract)
            elif abstract in abstracts and title == heading:
                first = body.partition("\n\n")[0]
                if _words(strip_links(first)) == notice:
                    return ("possible_paywall", ABSTRACT_PREVIEW)
    return ()
