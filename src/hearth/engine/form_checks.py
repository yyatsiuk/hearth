"""Read the controls a page presents as a sign-in or visitor check."""

import re
from collections.abc import Iterator
from urllib.parse import urljoin, urlsplit

from hearth.connected_browser.origins import normalize_origin
from hearth.engine.content import content_units
from hearth.engine.snapshot.model import Node, PageSnapshot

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


# The Amazon interstitial uses a captcha form, yet never says "captcha" or "human".
# A redirect, consent or landing page can also say to press Continue. Its form has
# to identify a visitor check in its own action, not in a return URL or a hidden value.
_CHECK_PATH = re.compile(
    r"captcha|(?:^|[/_.-])(?:challenge|human[-_]check|verify[-_]human)(?:$|[/_.-])", re.I
)
_PRESS = re.compile(
    r"\b(?:click|press|tap|activate|select)\s+(?:(?:the|this)\s+)?"
    r"(?:(?:button(?:\s+below)?|here|below)\s+)?to\s+(?:continue|proceed)\b",
    re.I,
)


# wall-461 supplied only the robot question, a negative answer and a checkbox.
_ROBOT_QUESTION = re.compile(r"(are you a robot\?)\s*(?:no|yes no|no yes)", re.I)


def _controls(root: Node) -> list[Node]:
    return [
        n
        for n in _elements(root)
        if n.tag in {"input", "button", "select", "textarea"}
        and n.rect
        and min(n.rect.width, n.rect.height) > 0
    ]


def _robot_controls(root: Node) -> bool:
    kinds = [
        n.attrs.get("type", "submit" if n.tag == "button" else "text").lower()
        for n in _controls(root)
    ]
    return kinds in (["checkbox"], ["radio", "radio"], ["submit", "submit"], ["button", "button"])


def visitor_check_prompt(snapshot: PageSnapshot, visible: str) -> str | None:
    if snapshot.http_status not in {200, 403} or len(visible) > 2000:
        return None
    text = " ".join(visible.split())
    robot = _ROBOT_QUESTION.fullmatch(text)
    instruction = _PRESS.search(text)
    if not (robot or instruction) or content_units(text) > 60:
        return None
    nodes = tuple(_elements(snapshot.root))
    if any(n.tag == "article" for n in nodes):
        return None
    if robot:
        return robot[1] if _robot_controls(snapshot.root) else None
    assert instruction is not None
    forms = [n for n in nodes if n.tag == "form"]
    if len(forms) != 1:
        return None
    return instruction.group() if _check_submit(forms[0], snapshot.title) else None


def _check_submit(form: Node, title: str) -> bool:
    controls = _controls(form)
    if len(controls) != 1:
        return False
    button = controls[0]
    if button.attrs.get("type", "submit" if button.tag == "button" else "").lower() != "submit":
        return False
    action = button.attrs.get("formaction", form.attrs.get("action", ""))
    try:
        path = urlsplit(action).path
    except ValueError:
        return False
    return bool(_CHECK_PATH.search(path)) or title.casefold() in {
        "security check",
        "human verification",
    }
