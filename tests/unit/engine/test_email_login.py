from dataclasses import replace

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

URL = "https://app.example.org/accounts/login/code/"
BOX = Rect(0, 0, 200, 32)
EMAIL = Node("input", attrs={"type": "email", "autocomplete": "email"}, rect=BOX)
BUTTON = Node(
    "button",
    attrs={"type": "submit"},
    children=(Node("#text", text="Request Code", rect=BOX),),
    rect=BOX,
)
FORM = Node(
    "form",
    attrs={"method": "post", "action": "/accounts/login/code/"},
    children=(EMAIL, BUTTON),
    rect=BOX,
)


def evidence(
    form: Node, *, title: str = "Sign In", base: str = "", headers: dict[str, str] | None = None
) -> str | None:
    head = Node("head", children=(Node("base", attrs={"href": base}),) if base else ())
    root = Node("html", children=(head, Node("body", children=(form,))))
    snapshot = PageSnapshot(URL, URL, root, http_status=200, headers=headers or {}, title=title)
    return from_snapshot(snapshot, ScrapeOptions()).meta.get("login_evidence")


def test_same_origin_email_code_login_qualifies_for_a_granted_session() -> None:
    assert evidence(FORM) == "email_code_form"


@pytest.mark.parametrize(
    "form",
    [
        replace(FORM, attrs={"method": "get"}),
        replace(FORM, attrs={"method": "post", "action": "https://idp.example.org/login"}),
        replace(
            FORM,
            children=(EMAIL, replace(BUTTON, attrs={"formaction": "https://idp.example.org/"})),
        ),
        replace(
            FORM,
            children=(
                EMAIL,
                replace(BUTTON, children=(Node("#text", text="Subscribe", rect=BOX),)),
            ),
        ),
        replace(FORM, children=(replace(EMAIL, rect=None), BUTTON)),
        replace(FORM, children=(replace(EMAIL, attrs={"type": "email", "disabled": ""}), BUTTON)),
        Node("div", attrs={"hidden": ""}, children=(FORM,)),
        Node("iframe", children=(FORM,)),
        replace(FORM, children=(replace(EMAIL, shadow_root=True), BUTTON)),
        replace(FORM, children=(EMAIL, Node("form", children=(BUTTON,)))),
    ],
)
def test_other_forms_do_not_trigger_automatic_session_use(form: Node) -> None:
    assert evidence(form) is None


def test_email_login_requires_sign_in_title_and_honors_limits_and_the_document_base() -> None:
    assert evidence(FORM, title="Reset password") is None
    assert evidence(FORM, base="https://idp.example.org/") is None
    assert evidence(FORM, headers={"Retry-After": "0"}) is None


def test_a_base_in_a_child_document_cannot_change_the_forms_origin() -> None:
    foreign_base = Node("base", attrs={"href": "https://idp.example.org/"})
    assert (
        evidence(Node("main", children=(Node("iframe", children=(foreign_base,)), FORM)))
        == "email_code_form"
    )
