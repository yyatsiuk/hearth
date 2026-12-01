"""An interactive verification prompt in the place of a page's own content."""

import re
from collections.abc import Iterator
from importlib.resources import files

from hearth.engine.content import content_units
from hearth.engine.snapshot import Node, PageSnapshot, walk

_PHRASES = tuple(
    phrase
    for line in files("hearth.engine")
    .joinpath("verification_phrases.txt")
    .read_text("utf-8")
    .splitlines()
    if line and not line.startswith("#")
    for phrase in line.split("|")[1:]
)
_COUNTDOWN = re.compile(
    r"(?:timeout|time left|remaining|expires|超时|剩余).{0,14}"
    r"\d{1,3}\s*(?:s(?:ec(?:ond)?s?)?\b|秒)",
    re.I,
)
_WIDGET = re.compile(r"captcha|human[-_ ]?verification|verification[-_ ]?(?:widget|slider)", re.I)
# Prompt labels may begin with a puzzle glyph and end in punctuation. An article title
# which merely quotes the instruction ("Verify you are human: why sites ask") is different.
_LABEL = re.compile(r"^[^\w]*|[^\w]*$")


def _shown(node: Node) -> str:
    return " ".join(
        " ".join(c.text for c in walk(node) if c.rect and c.text.strip()).casefold().split()
    )


def _challenge(region: Node) -> bool:
    shown = [n for n in walk(region) if n.rect is not None]
    labels = [_LABEL.sub("", _shown(n)).removeprefix("please ") for n in shown if n.tag == "#text"]
    prompt = any(label in _PHRASES for label in labels)
    named = any(
        _WIDGET.search(n.attrs.get("class", "") + " " + n.attrs.get("id", "")) for n in shown
    )
    if not (prompt or named):
        return False
    control = any(
        n.attrs.get("role") == "slider"
        or n.attrs.get("draggable") == "true"
        or (n.tag == "input" and n.attrs.get("type") in {"range", "checkbox"})
        for n in shown
    )
    timer = any(n.attrs.get("role") == "timer" and _shown(n) for n in shown) or any(
        len(label) <= 40 and _COUNTDOWN.search(label) for label in labels
    )
    return (prompt and (control or timer)) or (named and control and timer)


def _body_blocks(node: Node) -> Iterator[Node]:
    if node.tag in {"nav", "footer", "header", "aside", "a"} or node.attrs.get("role") in {
        "banner",
        "contentinfo",
        "navigation",
        "menu",
    }:
        return
    if node.rect and node.tag in {"p", "blockquote", "pre", "h1", "h2"}:
        yield node
    for child in node.children:
        yield from _body_blocks(child)


def _has_prose(root: Node, region: Node) -> bool:
    inside = {id(n) for n in walk(region)}
    shown = _shown(region)
    known_prompt = any(p in shown for p in _PHRASES)
    for block in _body_blocks(root):
        text = _shown(block)
        if not text or any(p in text for p in _PHRASES) or _COUNTDOWN.search(text):
            continue
        if block.tag in {"h1", "h2"}:
            # In an unfamiliar language, the widget's own heading can be the prompt.
            if known_prompt or id(block) not in inside:
                return True
            continue
        # A short instruction can belong to the challenge. A paragraph outside it
        # or a sustained passage inside it can be the article explaining the demo.
        if not any(n.tag == "a" for n in walk(block)) and content_units(text) >= (
            24 if id(block) in inside else 6
        ):
            return True
    return False


def timed_check(snapshot: PageSnapshot, visible: str) -> bool:
    """Require evidence within one region and keep prose about, or around, a demonstration."""
    text = " ".join(visible.casefold().split())
    if not any(p in text for p in _PHRASES) and not any(
        n.attrs.get("role") == "timer" or _COUNTDOWN.search(n.text)
        for n in walk(snapshot.root)
        if n.rect
    ):
        return False
    nodes = [n for n in walk(snapshot.root) if n.rect is not None]
    regions = (
        n for n in reversed(nodes) if n.tag in {"form", "section", "div", "article", "main", "body"}
    )
    for region in regions:
        if not _challenge(region):
            continue
        return not _has_prose(snapshot.root, region)
    return False
