"""Identify a search locale from letters before topic folding removes distinctions."""

import unicodedata

_CYRILLIC = frozenset("абвгґдеєёжзиіїйклмнопрстуфхцчшщъыьэюя")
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
        uk = not letters.isdisjoint("іїєґ")
        ru = not letters.isdisjoint("ыэъё")
        if uk != ru:
            return "uk" if uk else "ru"
    if scripts == {"ARABIC"} and by_script["ARABIC"] <= _ARABIC:
        return "ar"
    # Han alone is shared. Kana or Hangul identifies the accompanying script.
    if scripts - {"CJK", "IDEOGRAPHIC"} == {"HANGUL"}:
        return "ko"
    kana = {"HIRAGANA", "KATAKANA"}
    if scripts & kana and scripts <= kana | {"CJK", "IDEOGRAPHIC"}:
        return "ja"
    if len(scripts) == 1:
        return {"GREEK": "el", "HEBREW": "he"}.get(next(iter(scripts)))
    return None
