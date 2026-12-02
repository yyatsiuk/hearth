"""Remove question grammar before comparing individual passages to a question."""

import re

# The reader's word lists cover these languages (engine/verification_phrases.txt).
# Only strip a language's articles and auxiliaries when its question words are
# present: "die", "son", "comment" can name a perfectly good subject in English.
_GRAMMAR = (
    ("what which who whom whose why when where how does do did is are was were can could",
     "am been being have has had having will might shall whose whom this these those their "
     "them they our ours its we many much than"),
    ("qué cuál cuáles cuándo cómo dónde quién cuánto cuántos",
     "es son el la los las del de por para con en un una se"),
    ("wie welche welcher welches welchen was wann warum wo",
     "ist sind war waren hat haben wird werden der die das dem den des ein eine einer "
     "einem einen und oder mit von im zu zur zum für"),
    ("quel quelle quels quelles pourquoi quand combien comment où",
     "le la les un une de des du au aux par pour dans avec sur et ou que qui ce cette est sont"),
    ("qual quais quando como onde quem quanto quantos",
     "o a os as um uma do da dos das de no na nos nas e para com que é são"),
    ("что какой какая как какие когда где почему сколько",
     "в во на с со по и из ли для у от это этот эта или"),  # noqa: RUF001 (Russian function words)
    ("quale quali quanto quanti quando come dove perché chi",
     "il la lo gli le un una del della di da per che con sono è"),
    ("wat welke welk wie wanneer waar waarom hoeveel hoe",
     "is zijn het de een van voor met en of op in bij aan"),
    ("co jaki jaka jakie ile kiedy gdzie jak dlaczego",
     "to jest są w we na do od po czy ze za z i oraz"),
)  # fmt: skip
_GROUPS = [(set(cues.split()), set((cues + " " + fillers).split())) for cues, fillers in _GRAMMAR]
_WORD = re.compile(r"[^\W_]+")
_JA = re.compile(
    r"何ですか|についての|について|ですか|でしょうか|ますか|ください|どのように|どれくらい|どれ|いつ|どこ|なぜ|なに|[はのをがにでと]"
)
_ZH = re.compile(
    r"请问|請問|什么|什麼|怎么|怎麼|如何|为什么|為什麼|哪些|哪个|哪個|多少|的|是|嗎|吗"
)
_JA_QUESTION = re.compile("ですか|ますか|でしょうか|どのように|ください")
_ZH_QUESTION = re.compile(
    "请问|請問|什么|什麼|怎么|怎麼|如何|为什么|為什麼|哪些|哪个|哪個|多少|嗎|吗"
)


def content_query(query: str) -> str:
    """Keep the source spellings of identifiers, names and the words being asked about."""
    if _JA_QUESTION.search(query):
        query = _JA.sub(" ", query)
    elif _ZH_QUESTION.search(query):
        query = _ZH.sub(" ", query)
    query = re.sub(r"^number of\s+", "", query, flags=re.I)
    words = set(_WORD.findall(query.casefold()))
    # Choose the strongest language cue so Dutch "wie" does not remove German nouns.
    # The English word "was" alone is ambiguous, as is French "comment" in a keyword list.
    cues, grammar = max(_GROUPS, key=lambda pair: len(words & pair[0]) + len(words & pair[1]) / 100)
    if not words & cues:
        return query
    # Unmarked keyword lists are common. A question word can itself be a technical
    # term ("comment syntax"), so also require question punctuation or an auxiliary.
    if "?" not in query and len(words & grammar) < 2:
        return query
    if cues is _GROUPS[0][0]:
        query = re.sub(r"\bhow (many|much)\b", " ", query, flags=re.I)
        query = re.sub(r"\bcall(?:ed)?\b", " ", query, flags=re.I) if "why" in words else query
    # Inside an option, an identifier or a quoted phrase these spellings are names.
    return re.sub(
        r'`[^`]*`|"[^"]*"|--[\w-]+|[\w]+(?:[._+-][\w]+)*',
        lambda m: " " if m[0].casefold() in grammar else m[0],
        query,
    )
