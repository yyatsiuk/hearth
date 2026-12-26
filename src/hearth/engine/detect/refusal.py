"""A page that only refuses, or only asks for proof of being a person, sent as if it were the page.

A title or a heading that names the refusal is not enough: a manual page about "403 Forbidden"
and a forum question titled "Access denied" carry it too. The page must also say nothing else:
each of its sentences speaks to this visitor about the refusal, says whom to tell, or is a
reference number.
"""

import re

from hearth.engine.content import content_units
from hearth.engine.detect.check_page import HOLDING_UNITS

# The refusal as a whole title or heading.
DENIED = re.compile(
    r"(?:error\s*)?(?:http\s*)?(?:403\W*)?(?:(?:access\s+(?:to\s+this\s+(?:page|site|website)\s+)?"
    r"(?:is\s+|has\s+been\s+)?(?:denied|blocked|restricted)|forbidden"
    r"|request\s+(?:blocked|denied|rejected)"
    r"|(?:sorry,?\s+)?you\s+have\s+been\s+blocked)\W*)+",
    re.I,
)
# A sentence that speaks about this visitor's request has both of these. A question, the
# visitor's own "I" and the words of an explanation are somebody writing about refusals.
_VISITOR = re.compile(
    r"\b(?:you|your|this\s+(?:page|site|website|server|resource|url|address|request))\b", re.I
)
_REFUSED = re.compile(
    r"\b(?:access|denied|blocked|forbidden|refused|rejected|restricted|permission"
    r"|not\s+(?:allowed|authori[sz]ed|permitted))\b",
    re.I,
)
_ABOUT_REFUSALS = re.compile(
    r"\?|\bI\b|\b(?:[Mm]y|[Mm]eans?|[Ii]ndicates?|[Oo]ccurs?|[Hh]appens?|[Uu]sually"
    r"|[Tt]ypically|[Ss]tatus\s+code|[Ww]hen)\b"
)
# What else a refusal page holds: whom to tell, a way out, a reference, a server's name.
_BESIDE = re.compile(
    r"(?:please\s+)?(?:contact|e-?mail|reach\s+out\s+to)\b.*"
    r"\b(?:administrator|admin|support|webmaster|owner|help\s?desk|us|team)\b.*"
    r"|if\s+you\s+(?:believe|think|feel)\b.*\b(?:error|mistake|wrong)\b.*"
    r"|(?:(?:go|return)\s+)?(?:back\s+)?(?:to\s+)?(?:the\s+)?"
    r"(?:home(?:\s?page)?|previous\s+page|back)\.?"
    r"|(?:server\s+)?error\.?"
    r"|(?:your\s+)?(?:reference|ref|request|incident|support|event|error|ray|trace|correlation"
    r"|client|ip|http)(?:[\s-]+(?:id|code|number|no|address|reference))*"
    r"\s*(?:[#:]|is\b|no\.)?\s*[\w.:/#-]*\d[\w.:/#-]*"
    r"|\S*[\d/#]\S*|nginx|apache|openresty|cloudflare|varnish|\W+",
    re.I,
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
# The size `held_back` and `thin_content` name: a longer page says something else too.
_ALMOST_EMPTY = 50


def only_refuses(title: str, names: list[str], text: str) -> str | None:
    """The refusal a page names when it holds nothing else, or None.

    `names` are the parts of the title, so a site's name beside the refusal is not content.
    """
    if content_units(text) >= _ALMOST_EMPTY:
        return None
    lines = [bare for line in text.splitlines() if (bare := line.strip().lstrip("#").strip())]
    if not lines:
        return None
    named = next(
        (n.strip() for n in (title, *names, lines[0]) if DENIED.fullmatch(n.strip())), None
    )
    if named is None:
        return None
    titles = {name.strip().casefold() for name in (title, *names)}
    sentences = (
        s for line in lines if line.casefold() not in titles for s in _SENTENCE_END.split(line)
    )
    return named if all(_of_a_refusal(sentence) for sentence in sentences) else None


def _of_a_refusal(sentence: str) -> bool:
    if DENIED.fullmatch(sentence) or _BESIDE.fullmatch(sentence):
        return True
    return (
        _VISITOR.search(sentence) is not None
        and _REFUSED.search(sentence) is not None
        and _ABOUT_REFUSALS.search(sentence) is None
    )


# A request to prove being a person, as a whole title or first line, in the languages of
# verification_phrases.txt. A live shop asked it in its own words above a puzzle (2026-12-26).
_PROOF = re.compile(
    r"\W*(?:"
    # en
    r"(?:(?:please|kindly|we\s+(?:need|want)\s+to|let(?:['\u2019]?s))\s+)*"
    r"(?:(?:verify|confirm|prove|make\s+sure|check)(?:\s+that)?\s+)"
    r"(?:(?:you(?:['\u2019]re|\s+are)|it(?:['\u2019]s|\s+is)(?:\s+really)?\s+you(?:\s+and)?)\s+)"
    r"(?:(?:a\s+)?human|not\s+(?:a\s+)?(?:ro)?bot)"
    r"|are\s+you\s+(?:a\s+)?(?:human|(?:ro)?bot)"
    # ru
    r"|(?:пожалуйста,?\s+)?(?:(?:мы\s+хотим|нам\s+нужно)\s+)?"
    r"(?:подтвердите|докажите|убедиться|убедимся),?\s+что\s+"
    r"(?:вы\s+(?:[-\u2013\u2014]\s*)?(?:не\s+(?:ро)?бот|человек)"  # noqa: RUF001
    r"|[\w\s]{0,40}?(?:вами|вы),?\s+а\s+не\s+(?:с\s+)?(?:ро)?бот(?:ом)?)"  # noqa: RUF001
    r"|вы\s+не\s+(?:ро)?бот"  # noqa: RUF001
    # es, pt, it
    r"|(?:por\s+favor,?\s+)?(?:verifica|verifique|confirma|confirme|conferma|demuestra)\s+"
    r"(?:(?:que|se|di)\s+)?(?:(?:no\s+eres|no\s+es\s+usted|voc\u00ea\s+n\u00e3o\s+\u00e9"
    r"|non\s+essere|di\s+non\s+essere|non\s+sei)\s+(?:un\s+|um\s+)?rob(?:ot|\u00f4)"
    r"|(?:eres|es|voc\u00ea\s+\u00e9|di\s+essere)\s+(?:un\s+|um\s+)?(?:humano|umano))"
    # de, nl
    r"|(?:bitte\s+)?best\u00e4tigen\s+sie,?\s+dass\s+sie\s+"
    r"(?:kein\s+(?:ro)?bot(?:er)?|ein\s+mensch)(?:\s+sind)?"
    r"|bevestig\s+dat\s+(?:je|u)\s+(?:geen\s+robot|een\s+mens)\s+(?:bent)"
    # fr, pl
    r"|(?:veuillez\s+)?(?:confirmez|confirmer|v\u00e9rifiez|prouvez)\s+que\s+vous\s+"
    r"(?:n['\u2019]\u00eates\s+pas\s+un\s+robot|\u00eates\s+(?:un\s+)?humain)"
    r"|potwierd\u017a,?\s+\u017ce\s+(?:nie\s+jeste\u015b\s+robotem|jeste\u015b\s+cz\u0142owiekiem)"
    # ja, zh
    r"|(?:私は|あなたが)?(?:ロボットではない|人間である)ことを(?:確認|証明)(?:してください|します)"
    r"|请?(?:验证|确认|证明)[您你]?(?:不是机器人|是真人|是人类)"
    r")(?:\s+(?:to|before|чтобы)\b[^.!?]{0,60})?\W*",
    re.I,
)
# A sentence of a check speaks to this visitor (or tells them what to do) ...
_ADDRESSED = re.compile(
    r"\b(?:you|your|please|complete|solve|drag|slide|rotate|click"
    r"|вы|вас|вам|ваш\w*|пожалуйста|пройдите|решите|поверните|разверните|перетащите|нажмите"
    r"|usted|su|tu|por\s+favor|completa|complete|voc\u00ea|seu|sua|completi"
    r"|du|sie|dein\w*|ihr\w*|bitte|je|uw|voltooi|vous|votre|veuillez|twoj\w*|rozwi\u0105\u017c)\b"
    r"|お使い|ください|您|你|请",
    re.I,
)
# ... about the check itself.
_CHECKING = re.compile(
    r"(?:captcha|javascript|cookies?|robot|bot\b|human|person\b|automated|browser|puzzle|slider"
    r"|\bcheck\b|verif|security|access|\bsite\b|picture|image"
    r"|провер|браузер|робот|человек|автоматизир|изображен|картинк|капч|сайт|доступ"
    r"|verific|navegador|humano|acceder|acessar|sitio"
    r"|sicherheit|pr\u00fcfung|roboter|mensch|seite|v\u00e9rifi|navigateur|site"
    r"|controle|verifica|sito|stron|przegl\u0105dark"
    r"|ロボット|ブラウザ|チェック|確認|机器人|验证|浏览器)",
    re.I,
)
# What else a check holds, in any of those languages: an address, a time or a reference number,
# the question why it is shown, the list of reasons and whom to contact.
_ASIDE = re.compile(
    r"[^.!?:]{0,40}:\s*[\w.:/#+-]*\d[\w.:/#+-]*"
    r"|[\d\s.:/+TZ-]+"
    r"|(?:why|зачем|почему)\b[^.!?]{0,60}(?:\bthis\b|check|verif|провер|captcha)[^.!?]{0,40}\?"
    r"|(?:possible\s+reasons|возможные\s+причины)\s*:?"
    r"|(?:please\s+)?(?:contact\s+(?:support|us)|свяжитесь\s+с\s+\w+)\b[^?]{0,60}",  # noqa: RUF001
    re.I,
)
# Somebody writing about checks, not a check.
_ABOUT_CHECKS = re.compile(
    r"\?|\bI\b|\b(?:[Mm]y|[Mm]eans?|[Uu]sually|[Tt]ypically|[Ww]hen|[Ss]ites|[Ww]ebsites|[Yy]our\s+(?:visitors|users))\b"
    r"|\b(?:[Оо]бычно|[Сс]айты|[Оо]значает)\b"  # noqa: RUF001
)


def only_asks_proof(title: str, names: list[str], text: str) -> str | None:
    """The request a page makes when it holds nothing but a visitor check, or None."""
    # A check and its explanation: the holding page's size (check_page.py).
    if content_units(text) >= HOLDING_UNITS:
        return None
    lines = [bare for line in text.splitlines() if (bare := line.strip().lstrip("#").strip())]
    if not lines:
        return None
    named = next(
        (n.strip() for n in (title, *names, lines[0]) if _PROOF.fullmatch(n.strip())), None
    )
    if named is None:
        return None
    titles = {name.strip().casefold() for name in (title, *names)}
    sentences = (
        s for line in lines if line.casefold() not in titles for s in _SENTENCE_END.split(line)
    )
    return named if all(_of_a_check(sentence) for sentence in sentences) else None


def _of_a_check(sentence: str) -> bool:
    if _PROOF.fullmatch(sentence) or _ASIDE.fullmatch(sentence) or _BESIDE.fullmatch(sentence):
        return True
    return (
        _ADDRESSED.search(sentence) is not None
        and _CHECKING.search(sentence) is not None
        and _ABOUT_CHECKS.search(sentence) is None
    )
