"""A short page that only asks the visitor to prove they are a person is a check, not a page."""

import pytest

from hearth.engine.detect import detect
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import Document, ScrapeOptions

URL = "https://shop.example/blue-garden-chair"
HTML = {"content-type": "text/html"}

CHECKS = {
    "en": (
        "",
        "Please confirm that you are not a robot.\nComplete the check below to reach the site.\n"
        "2031-01-02 10:11:12 +0000\nYour IP: 203.0.113.9\nRequest ID: a1B2c3D4\n"
        "Why do I have to do this?\nSomething about your browser caught our attention.\n"
        "Possible reasons:\nYou are clicking faster than a person can\n"
        "An extension is blocking JavaScript in your browser",
    ),
    "ru": (
        "",
        "Нам нужно убедиться, что запросы отправляете вы, а не робот.\n"  # noqa: RUF001
        "Подтвердите, что вы не робот.\nРешите проверку, чтобы открыть сайт.\n"  # noqa: RUF001
        "2031-01-02 10:11:12 +0000\nВаш IP:  203.0.113.9\nID запроса: a1B2c3D4\n"  # noqa: RUF001
        "Поверните изображение правильно\nПочему появилась эта проверка?\n"  # noqa: RUF001
        "Ваш браузер ведёт себя необычно.\nВозможные причины:\n"  # noqa: RUF001
        "Вы открываете страницы быстрее, чем это делает человек\n"
        "Расширение блокирует javascript в вашем браузере",
    ),
    "ru_own_words": (
        "",
        "Мы хотим убедиться, что общаемся именно с вами, а не с роботом.\n"  # noqa: RUF001
        "Пожалуйста, пройдите проверку, чтобы продолжить.",
    ),
    "es": ("Verifica que no eres un robot", "Completa la verificación para acceder al sitio."),
    "de": (
        "Bestätigen Sie, dass Sie kein Roboter sind",
        "Bitte lösen Sie die Sicherheitsprüfung in Ihrem Browser.\nIhre IP: 203.0.113.9",
    ),
    "fr": (
        "Confirmez que vous n'êtes pas un robot",
        "Veuillez compléter la vérification pour accéder au site.",
    ),
    "pt": ("Confirme que você não é um robô", "Complete a verificação para acessar o site."),
    "it": ("Conferma di non essere un robot", "Completa la verifica per accedere al sito."),
    "nl": ("Bevestig dat je geen robot bent", "Voltooi de controle om de site te openen."),
    "pl": ("Potwierdź, że nie jesteś robotem", "Rozwiąż captcha, aby wejść na stronę."),
    "ja": (
        "私はロボットではないことを確認してください",
        "お使いのブラウザでチェックを完了してください。",
    ),
    "zh": ("请验证您不是机器人", "请完成验证后访问本网站。"),
    "site_name_title": (
        "Are you a robot? | Lantern Goods",
        "Please verify you are a human to continue.\nIf you believe this is an error, "
        "please contact support.",
    ),
}

GENUINE = {
    "article": (
        "Are you a robot?",
        "Are you a robot?\nSites ask this to keep automated scripts away. The first such test "
        "showed distorted letters.",
    ),
    "help": (
        "About the visitor check",
        "Verify you are human\nThis message means the site wants to check your browser.\n"
        "Clear your cookies and reload.",
    ),
    "manual": (
        "Human check settings",
        "Confirm you are human\nUse this option to show your visitors a check before the form.",
    ),
    "explains_captcha": (
        "What is a CAPTCHA?",
        "What is a CAPTCHA?\nA CAPTCHA is a test that tells people and programs apart. "
        "You type the letters you see in a picture.",
    ),
    "contact_form": (
        "Contact us",
        "Contact us\nOur workshop answers within two days.\nName\nMessage\n"
        "Please confirm you are not a robot.\nSend",
    ),
    "beside_content": (
        "Blue garden chair",
        "Verify you are human\nThe blue garden chair folds flat and costs 40 euros.",
    ),
    "forum_question": (
        "Are you a robot?",
        "Are you a robot?\nI keep getting this in my browser. How do you get rid of it?",
    ),
    "ru_article": (
        "Подтвердите, что вы не робот",
        "Подтвердите, что вы не робот\nТакую проверку сайты используют против спама. "  # noqa: RUF001
        "Обычно она занимает несколько секунд.",
    ),
    "no_request": (
        "Browser help",
        "Browser help\nYour browser stores cookies for each site you visit.",
    ),
}


@pytest.mark.parametrize("name", CHECKS)
@pytest.mark.parametrize("status", [200, 403, None])
def test_a_page_that_only_asks_for_proof_is_a_check(name: str, status: int | None) -> None:
    title, text = CHECKS[name]
    verdict = detect(status, HTML, URL, title, text, "", rendered=True, requested_url=URL)
    assert verdict.status == "blocked"
    assert verdict.block is not None and verdict.block.kind == "waf_generic"


@pytest.mark.parametrize("name", GENUINE)
def test_a_page_about_checks_stays_ok(name: str) -> None:
    title, text = GENUINE[name]
    verdict = detect(200, HTML, URL, title, text, "", rendered=True, requested_url=URL)
    assert verdict.status == "ok", verdict.block


def test_a_login_form_with_the_request_stays_a_login_wall() -> None:
    text = "Confirm you are not a robot\nEmail\nPassword\nForgot your password?\nSign in"
    assert detect(200, HTML, URL, "Sign in", text, "", rendered=True).status == "login_wall"


def test_a_long_page_that_opens_with_the_request_stays_ok() -> None:
    text = "Are you a robot?\n" + "Please complete the check in your browser. " * 30
    assert detect(200, HTML, URL, "", text, "", rendered=True).status == "ok"


def _box(tag: str, *children: Node) -> Node:
    return Node(tag, children=children, rect=Rect(0, 0, 100, 20))


def _words(text: str) -> Node:
    return Node("#text", text=text, rect=Rect(0, 0, 100, 20))


def _rendered(title: str, blocks: list[Node]) -> Document:
    # A real read hands the detector its visible text on one line; the blocks are in the tree.
    root = _box("html", _box("body", *blocks))
    snapshot = PageSnapshot(URL, URL, root, title=title, http_status=200, headers=HTML)
    return from_snapshot(snapshot, ScrapeOptions())


@pytest.mark.parametrize("name", CHECKS)
def test_a_rendered_page_that_only_asks_for_proof_is_a_check(name: str) -> None:
    title, text = CHECKS[name]
    blocks = []
    for line in text.splitlines():
        # An emphasised value stays on its label's line.
        before, value, after = line.partition("203.0.113.9")
        inline = [_box("b", _words(value))] if value else []
        blocks.append(_box("div", _words(before), *inline, _words(after)))
    # A site's name as the title: the request is then found in the first block alone.
    document = _rendered(title or "Lantern Goods", blocks)
    assert document.status == "blocked", document.status
    assert document.block is not None and document.block.kind == "waf_generic"


def test_a_rendered_form_beside_the_request_is_not_this_check() -> None:
    blocks = [
        _box("div", _words("Please confirm you are not a robot.")),
        _box("label", _words("Name")),
        _box("label", _words("Message")),
        _box("button", _words("Send")),
    ]
    document = _rendered("Contact us", blocks)
    assert document.block is None or document.block.kind != "waf_generic"
