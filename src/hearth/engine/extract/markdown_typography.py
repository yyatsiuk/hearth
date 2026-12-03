"""Typographic uses of HTML sup/sub whose text can be read at the baseline."""

import re

from hearth.engine.content import ContentNode, content_units, plain, readable_text
from hearth.engine.extract.inline_text import BLOCK_TAGS
from hearth.engine.extract.markdown_math import is_equation_table, is_math_node
from hearth.text.ordinals import plain_ordinal

_ABBREVIATIONS = {"Mlle", "Mlles", "Mme", "Mmes", "Mgr", "Dr", "Drs", "No", "Nos", "Pr"}
_CAPITAL = re.compile(r"(?<!\w)([A-Z])$")
_WORD_END = re.compile(r"""[^\W\d_]{2,}[.,:;!?")'\u2019\u201d]*$""")
# The left side explicitly assigns or applies an operator to this base, e.g. "y = 2".
_FORMULA_BASE = re.compile(
    r"(?:=|(?<!\w)[a-zA-Z0-9)][ \t]*[-+*/^\u2212\u00d7÷])[ \t]*[+-]?(?:\d+|[A-Z])$"
)
_FORMULA_TAIL = re.compile(r"(?:[=+*/^\u2212\u00d7÷]|-\s)(?:\s*[(\w])")
_TRADEMARKS = {"TM": "™", "SM": "℠", "™": "™", "℠": "℠", "®": "®"}
_CENTS = re.compile(r"[.,]?[0-9]{2}")
_OPERATOR = re.compile(r"[-+*/=^<>|\u2212\u00d7÷·±⊗]")
_MATH_FUNCTIONS = {"sin", "cos", "tan", "log", "ln", "exp", "lim", "min", "max", "mod"}
_PRICE = re.compile(
    r"(?:[$€£¥₹]|\b(?:USD|CAD|AUD|NZD|GBP|EUR|CHF|CNY|INR))"
    r"[ \u00a0\u202f]*[0-9]+(?:[, \u00a0\u202f][0-9]{3})*$"
)


def _small_print(text: str) -> bool:
    if content_units(text) <= 2:
        return False
    # Operators divide a formula into terms. Spaces in "log n + 2k - 2" do not
    # turn a Bessel index (Fourier) into prose. A credit can contain a slash or dash.
    terms = _OPERATOR.split(text)
    if len(terms) == 1:
        return True
    for term in terms:
        words = re.findall(r"[^\W_]+", term)
        if (
            len(words) >= 2
            and words[0] not in _MATH_FUNCTIONS
            and any(w.isalpha() and len(w) > 1 for w in words)
        ):
            return True
    return False


def _replacement(node: ContentNode, before: str, lang: str) -> str | None:
    """Empty unwraps the children. A decimal point prefixes them. A sign replaces its letters."""
    if _small_print(readable_text(node)):
        return ""
    label = plain(node)
    if label in _TRADEMARKS:
        # Keep a publisher's link or emphasis around its ordinary trademark letters.
        return _TRADEMARKS[label] if all(c.tag == "#text" for c in node.children) else ""
    if node.tag != "sup":
        return None
    formula = _FORMULA_BASE.search(before)
    if formula and (len(label) == 1 or formula[0].startswith("=")):
        return None
    if _CENTS.fullmatch(label) and _PRICE.search(before):
        return "" if label.startswith((".", ",")) else "."
    capital = _CAPITAL.search(before)
    abbreviation = capital is not None and capital[1] + label in _ABBREVIATIONS
    # On a prose word these are note marks. A dagger on H or star on V can be an operator.
    note = bool(label and all(c in "*†‡§" for c in label) and _WORD_END.search(before))
    return "" if abbreviation or note or plain_ordinal(before, label, lang) else None


def typography_marks(root: ContentNode, language: str) -> dict[int, str]:
    """Read left context across inline wrappers but never across blocks or math objects."""
    marks: dict[int, str] = {}
    before = ""
    ambiguous: int | None = None

    def visit(node: ContentNode, lang: str) -> None:
        nonlocal before, ambiguous
        if (
            is_math_node(node)
            or is_equation_table(node)
            or node.tag in {"msup", "msub", "msubsup", "var", "code", "pre"}
            or not {"math", "ltx_Math"}.isdisjoint(node.attrs.get("class", "").split())
        ):
            before = ""
            ambiguous = None
            return
        if node.tag == "#text":
            if ambiguous is not None and (right := node.text.lstrip()):
                # An operator on the right also identifies a formula: 2^e + 1.
                if _FORMULA_TAIL.match(right):
                    marks.pop(ambiguous, None)
                ambiguous = None
            before = (before + node.text[-120:])[-120:]
            return
        boundary = node.tag in BLOCK_TAGS or node.tag == "br"
        if boundary and node is not root:
            before = ""
            ambiguous = None
        if "lang" in node.attrs:
            lang = node.attrs["lang"].lower().partition("-")[0]
        if node.tag in {"sup", "sub"}:
            ambiguous = None
            if not {"ltx_sup", "ltx_sub"}.isdisjoint(node.attrs.get("class", "").split()):
                before = ""
                return
            if (replacement := _replacement(node, before, lang)) is not None:
                marks[id(node)] = replacement
        for child in node.children:
            visit(child, lang)
        if boundary:
            before = ""
            ambiguous = None
        elif node.tag in {"sup", "sub"}:
            # A finished mathematical operand can be the left side of another operation.
            before = "" if id(node) in marks else ")"
            if node.tag == "sup" and marks.get(id(node)) == "":
                label = plain(node)
                if len(label) == 1 and label.isalpha():
                    ambiguous = id(node)

    visit(root, language.lower().replace("_", "-").partition("-")[0])
    return marks
