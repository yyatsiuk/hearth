"""TeX from a MathML tree that carries no TeX of its own.

A page that sets its formulas in MathML without an `<annotation encoding="application/x-tex">`
gave only the flattened text of the tokens ("x 2" for x squared, "a b" for a fraction). This
module writes the common elements as TeX: tokens, rows, fractions, roots, scripts, big operators
with limits, accents, fences and matrices. An element it does not know makes the whole formula
`None`, so a caller keeps its plain reading of the whole formula, never half of one.
"""

# ruff: noqa: RUF001 - the tables are the characters pages write, which look like ASCII

import re

from hearth.engine.content import ContentNode, plain

_LOWER = "αβγδζηθικλμνξοπρστυχψω"
_UPPER = "ΓΔΘΛΞΠΣΥΦΨΩ"
_LOWER_NAMES = (  # noqa: SIM905 - a word list reads better than a list of strings
    "alpha beta gamma delta zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau "
    "upsilon chi psi omega"
).split()
_UPPER_NAMES = "Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega".split()  # noqa: SIM905
_GREEK = {
    **{c: rf"\{n}" for c, n in zip(_LOWER, _LOWER_NAMES, strict=True)},
    **{c: rf"\{n}" for c, n in zip(_UPPER, _UPPER_NAMES, strict=True)},
    # TeX's \phi and \epsilon are the glyphs U+03D5 and U+03F5; \varphi and \varepsilon the others.
    "ε": r"\varepsilon",
    "ϵ": r"\epsilon",
    "φ": r"\varphi",
    "ϕ": r"\phi",
    "ϑ": r"\vartheta",
    "ϱ": r"\varrho",
    "ς": r"\varsigma",
    "ο": "o",
}
_OPERATORS = {
    "×": r"\times",
    "·": r"\cdot",
    "⋅": r"\cdot",
    "−": "-",
    "±": r"\pm",
    "∓": r"\mp",
    "÷": r"\div",
    "≤": r"\leq",
    "≥": r"\geq",
    "≠": r"\neq",
    "≈": r"\approx",
    "≡": r"\equiv",
    "∼": r"\sim",
    "∝": r"\propto",
    "→": r"\to",
    "←": r"\leftarrow",
    "⇒": r"\Rightarrow",
    "⇐": r"\Leftarrow",
    "⇔": r"\Leftrightarrow",
    "↔": r"\leftrightarrow",
    "∞": r"\infty",
    "∂": r"\partial",
    "∇": r"\nabla",
    "∑": r"\sum",
    "∏": r"\prod",
    "∫": r"\int",
    "∮": r"\oint",
    "∈": r"\in",
    "∉": r"\notin",
    "⊂": r"\subset",
    "⊆": r"\subseteq",
    "∪": r"\cup",
    "∩": r"\cap",
    "⋃": r"\bigcup",
    "⋂": r"\bigcap",
    "∀": r"\forall",
    "∃": r"\exists",
    "∧": r"\wedge",
    "∨": r"\vee",
    "¬": r"\neg",
    "∅": r"\emptyset",
    "…": r"\ldots",
    "⋯": r"\cdots",
    "′": "'",
    "⟨": r"\langle",
    "⟩": r"\rangle",
    "∣": "|",
    "‖": r"\|",
    "∥": r"\parallel",
    "≪": r"\ll",
    "≫": r"\gg",
    "∘": r"\circ",
    "⊗": r"\otimes",
    "⊕": r"\oplus",
    "⊥": r"\perp",
    "∠": r"\angle",
    "°": r"^\circ",
    "∗": "*",
    # Invisible function application, times, separator and plus carry no mark in TeX.
    "⁡": "",
    "⁢": "",
    "⁣": "",
    "⁤": "",
    "{": r"\{",
    "}": r"\}",
    "%": r"\%",
    "&": r"\&",
    "#": r"\#",
    "$": r"\$",
    "_": r"\_",
}
_FUNCTIONS = frozenset(
    (  # noqa: SIM905
        "sin cos tan cot sec csc sinh cosh tanh arcsin arccos arctan log ln lg exp lim limsup "
        "liminf max min sup inf det dim ker deg gcd arg Pr"
    ).split()
)
# Operators whose limits sit above and below in display style; the script form says the same.
_LARGE = frozenset("∑∏∫∮⋃⋂") | _FUNCTIONS
_ACCENTS = {
    "¯": r"\bar",
    "‾": r"\bar",
    "ˉ": r"\bar",
    "^": r"\hat",
    "ˆ": r"\hat",
    "~": r"\tilde",
    "˜": r"\tilde",
    "→": r"\vec",
    "⃗": r"\vec",
    "˙": r"\dot",
    "¨": r"\ddot",
    "⃛": r"\dddot",
}
_TOKENS = frozenset({"mi", "mn", "mo", "mtext"})
_ROWS = frozenset({"math", "mrow", "mstyle", "mpadded"})
_TEXT_SPECIALS = str.maketrans(
    {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "#": r"\#",
        "%": r"\%",
        "&": r"\&",
        "_": r"\_",
        "$": r"\$",
        "^": r"\^{}",
        "~": r"\~{}",
    }
)
_COMMAND_END = re.compile(r"\\[A-Za-z]+$")


def _children(node: ContentNode) -> list[ContentNode]:
    return [c for c in node.children if c.tag != "#text" or c.text.strip()]


def _join(parts: list[str]) -> str:
    # `\theta` then `x` would read as the command `\thetax`: a space ends a command word.
    out = ""
    for part in (p for p in parts if p):
        if out and _COMMAND_END.search(out) and part[0].isalnum():
            out += " "
        out += part
    return out


def _all(nodes: list[ContentNode]) -> list[str] | None:
    parts = [_one(n) for n in nodes]
    return None if any(p is None for p in parts) else [p for p in parts if p is not None]


def _seq(node: ContentNode) -> str | None:
    parts = _all(_children(node))
    return None if parts is None else _join(parts)


def _glyph(char: str) -> str:
    return _GREEK.get(char) or _OPERATORS.get(char, char)


def _identifier(text: str) -> str:
    if len(text) > 1 and text.isascii() and text.isalpha():
        return rf"\{text}" if text in _FUNCTIONS else rf"\mathrm{{{text}}}"
    return _join([_glyph(c) for c in text])


def _token(node: ContentNode) -> str | None:
    if any(c.tag != "#text" for c in node.children):
        return None
    # Pages pad tokens with markup whitespace ("<mi>   Q   </mi>"); only a text token keeps spaces.
    text = " ".join(plain(node).split()) if node.tag == "mtext" else "".join(plain(node).split())
    if not text:
        return ""
    if node.tag == "mn":
        return text
    if node.tag == "mtext":
        return rf"\text{{{text.translate(_TEXT_SPECIALS)}}}"
    if node.tag == "mi":
        return _identifier(text)
    return _join([_glyph(c) for c in text])


def _base(node: ContentNode) -> str | None:
    """A script's base: a single token stands alone, anything longer is grouped."""
    text = _one(node)
    if text is None:
        return None
    return text if node.tag in _TOKENS and text else "{" + text + "}"


def _group(node: ContentNode) -> str | None:
    # A bare word as a script (the "nd" of 2nd, the "zz" of K_zz) stays letters, so the reader's
    # prose form for a simple atom still applies; \mathrm{nd} would hide it.
    word = "".join(plain(node).split())
    if node.tag == "mi" and word.isascii() and word.isalpha() and len(word) > 1:
        return "{" + word + "}"
    text = _one(node)
    return None if text is None else "{" + text + "}"


def _scripts(node: ContentNode) -> str | None:
    args = _children(node)
    if len(args) != (3 if node.tag == "msubsup" else 2):
        return None
    base = _base(args[0])
    rest = [_group(a) for a in args[1:]]
    if base is None or any(r is None for r in rest):
        return None
    if node.tag == "msubsup":
        return f"{base}_{rest[0]}^{rest[1]}"
    return f"{base}{'^' if node.tag == 'msup' else '_'}{rest[0]}"


def _over_under(node: ContentNode) -> str | None:  # noqa: PLR0911 - one return per form
    args = _children(node)
    if len(args) != (3 if node.tag == "munderover" else 2):
        return None
    base = _one(args[0])
    marks = [_group(a) for a in args[1:]]
    if base is None or any(m is None for m in marks):
        return None
    mark = "".join(plain(args[1]).split())
    if args[0].tag in {"mo", "mi"} and "".join(plain(args[0]).split()) in _LARGE:
        if node.tag == "munderover":
            return f"{base}_{marks[0]}^{marks[1]}"
        return f"{base}{'^' if node.tag == 'mover' else '_'}{marks[0]}"
    if node.tag == "mover" and args[1].tag == "mo" and mark in _ACCENTS:
        return f"{_ACCENTS[mark]}{{{base}}}"
    if node.tag == "munder" and args[1].tag == "mo" and mark in {"_", "‾", "¯"}:
        return rf"\underline{{{base}}}"
    if node.tag == "mover":
        return rf"\overset{marks[0]}{{{base}}}"
    if node.tag == "munder":
        return rf"\underset{marks[0]}{{{base}}}"
    return rf"\overset{marks[1]}{{\underset{marks[0]}{{{base}}}}}"


def _fence(node: ContentNode) -> str | None:
    parts = _all(_children(node))
    if parts is None:
        return None
    open_, close = node.attrs.get("open", "("), node.attrs.get("close", ")")
    separators = [c for c in node.attrs.get("separators", ",") if not c.isspace()]
    body = ""
    for index, part in enumerate(parts):
        if index and separators:
            body += separators[min(index - 1, len(separators) - 1)]
        body += part
    return _join([_glyph(open_), body, _glyph(close)]) if open_ or close else body


def _table(node: ContentNode) -> str | None:
    rows: list[str] = []
    for row in _children(node):
        cells = _children(row)
        if row.tag != "mtr" or any(c.tag != "mtd" for c in cells):
            return None
        texts = [_seq(c) for c in cells]
        if any(t is None for t in texts):
            return None
        rows.append("&".join(t for t in texts if t is not None))
    return r"\begin{matrix}" + r"\\".join(rows) + r"\end{matrix}" if rows else None


def _fraction(node: ContentNode) -> str | None:
    parts = _all(_children(node))
    if parts is None or len(parts) != 2:
        return None
    # linethickness="0" is a binomial or stacked pair, drawn without a bar.
    bare = node.attrs.get("linethickness", "").strip() in {"0", "0px", "0em"}
    return rf"\{'binom' if bare else 'frac'}{{{parts[0]}}}{{{parts[1]}}}"


def _root(node: ContentNode) -> str | None:
    parts = _all(_children(node))
    return None if parts is None or len(parts) != 2 else rf"\sqrt[{parts[1]}]{{{parts[0]}}}"


def _one(node: ContentNode) -> str | None:  # noqa: PLR0911 - one return per MathML element
    tag = node.tag
    if tag == "#text":
        return None if node.text.strip() else ""
    if tag in _TOKENS:
        return _token(node)
    if tag in _ROWS:
        return _seq(node)
    if tag == "semantics":
        # The first child is the presentation; the rest are other encodings of it.
        shown = [c for c in _children(node) if c.tag not in {"annotation", "annotation-xml"}]
        return _one(shown[0]) if shown else None
    if tag in {"msup", "msub", "msubsup"}:
        return _scripts(node)
    if tag in {"munder", "mover", "munderover"}:
        return _over_under(node)
    if tag == "mfrac":
        return _fraction(node)
    if tag == "msqrt":
        inner = _seq(node)
        return None if inner is None else rf"\sqrt{{{inner}}}"
    if tag == "mroot":
        return _root(node)
    if tag == "mfenced":
        return _fence(node)
    if tag == "mtable":
        return _table(node)
    if tag == "mspace":
        return r"\,"
    return None


def mathml_tex(node: ContentNode) -> str | None:
    """TeX for a `<math>` element, or None if any element in it is not understood."""
    source = _one(node)
    return source if source else None
