"""Identify a search locale from letters before topic folding removes distinctions."""

import unicodedata

_CYRILLIC = frozenset("абвгґдеєёжзиіїйклмнопрстуфхцчшщъыьэюя")
# Urdu and Persian add letters outside this alphabet.
_ARABIC = frozenset("ءآأؤإئابتثجحخدذرزسشصضطظعغفقكلمنهوىيّةٱ")


def letter_language(query: str) -> str | None:
    letters = {c for c in unicodedata.normalize("NFKC", query).lower() if c.isalpha()}
    by_script: dict[str, set[str]] = {}
    for c in letters:
        script = unicodedata.name(c, "").partition(" ")[0]
        if script != "LATIN":  # A product name such as Instagram can accompany any script.
            by_script.setdefault(script, set()).add(c)

    scripts = set(by_script)
    if scripts == {"CYRILLIC"} and by_script["CYRILLIC"] <= _CYRILLIC:
        uk = not letters.isdisjoint("їєґ") or set("іи") <= letters
        ru = not letters.isdisjoint("ыэё")
        if uk and letters.isdisjoint("ыэъё"):
            return "uk"
        if ru and letters.isdisjoint("іїєґ"):
            return "ru"
    if scripts == {"ARABIC"} and by_script["ARABIC"] <= _ARABIC:
        return "ar"
    # Han alone is shared. Kana or Hangul identifies the accompanying script.
    if scripts - {"CJK", "IDEOGRAPHIC"} == {"HANGUL"}:
        return "ko"
    kana = {"HIRAGANA", "KATAKANA"}
    if scripts & kana and scripts <= kana | {"CJK", "IDEOGRAPHIC", "KATAKANA-HIRAGANA"}:
        return "ja"
    return {"GREEK": "el", "HEBREW": "he"}.get(next(iter(scripts))) if len(scripts) == 1 else None
