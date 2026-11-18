"""Recognize a rendered email-code sign-in form on an application's own origin."""

import re
from collections.abc import Iterator
from urllib.parse import urljoin

from hearth.connected_browser.origins import normalize_origin
from hearth.engine.snapshot import Node, PageSnapshot

_SIGN_IN = re.compile(r"(?:sign in|log in|login)(?:\s*[-|\u2013\u2014].*)?", re.IGNORECASE)
# django-allauth's passwordless form uses "Request Code" under a "Sign In" title.
_SUBMIT_LABELS = {"request code", "send login code", "send sign-in code", "send sign-in link"}


def _elements(node: Node, *, visible: bool = True) -> Iterator[Node]:
    pending = [node]
    while pending:
        child = pending.pop()
        # Chrome flattens shadow trees in the snapshot, losing native form ownership.
        if child.frame_url or child.shadow_root or child.tag in {"iframe", "template"}:
            continue
        if visible and (
            any(name in child.attrs for name in ("hidden", "inert", "disabled"))
            or child.attrs.get("aria-hidden", "").lower() == "true"
            or child.styles.get("display") == "none"
            or child.styles.get("visibility") in {"hidden", "collapse"}
            or child.styles.get("opacity") == "0"
        ):
            continue
        yield child
        pending.extend(reversed(child.children))


def _email_and_submit(form: Node) -> bool:
    email = submit = False
    for node in _elements(form):
        if node.tag == "form" and node is not form:
            return False
        if node.tag not in {"input", "button"} or "form" in node.attrs:
            continue
        if not node.rect or min(node.rect.width, node.rect.height) <= 0:
            continue
        kind = node.attrs.get("type", "submit" if node.tag == "button" else "text").lower()
        if node.tag == "input" and kind == "email" and "readonly" not in node.attrs:
            email = True
        if kind != "submit" or "formaction" in node.attrs or "formmethod" in node.attrs:
            continue
        label = (
            node.attrs.get("value", "")
            if node.tag == "input"
            else "".join(n.text for n in _elements(node) if n.tag == "#text")
        )
        submit |= " ".join(label.lower().split()) in _SUBMIT_LABELS
    return email and submit


def has_email_code_form(snapshot: PageSnapshot) -> bool:
    if not _SIGN_IN.fullmatch(snapshot.title.strip()):
        return False
    try:
        origin = normalize_origin(snapshot.final_url)
        base = next(
            (
                n.attrs["href"]
                for n in _elements(snapshot.root, visible=False)
                if n.tag == "base" and "href" in n.attrs
            ),
            "",
        )
        for form in _elements(snapshot.root):
            if form.tag != "form" or form.attrs.get("method", "").lower() != "post":
                continue
            action = form.attrs.get("action", "")
            target = (
                urljoin(urljoin(snapshot.final_url, base), action) if action else snapshot.final_url
            )
            if normalize_origin(target) == origin and _email_and_submit(form):
                return True
    except ValueError:
        return False
    return False
