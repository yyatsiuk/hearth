"""The affected Adobe StandardEncoding slots (PDF 32000-1 Annex D).

Some producers put the named glyph's StandardEncoding slot number into ToUnicode as if
that number were a Unicode scalar, even when the painted byte is in another encoding.
"""

# Slot, glyph name and its actual Unicode character. All three must agree in the PDF.
GLYPHS = {
    170: ("/quotedblleft", "\u201c"),
    177: ("/endash", "\u2013"),
    178: ("/dagger", "\u2020"),
    179: ("/daggerdbl", "\u2021"),
    186: ("/quotedblright", "\u201d"),
    194: ("/acute", "\u00b4"),
    200: ("/dieresis", "\u00a8"),
    208: ("/emdash", "\u2014"),
    232: ("/Lslash", "\u0141"),
}
SUSPECTS = frozenset(map(chr, GLYPHS))
NAMES = {name: slot for slot, (name, _) in GLYPHS.items()}
ENCODINGS = {
    "/StandardEncoding": {slot: slot for slot in GLYPHS},
    "/WinAnsiEncoding": {
        134: 178,
        135: 179,
        147: 170,
        148: 186,
        150: 177,
        151: 208,
        168: 200,
        180: 194,
    },
    "/MacRomanEncoding": {
        160: 178,
        171: 194,
        172: 200,
        208: 177,
        209: 208,
        210: 170,
        211: 186,
        224: 179,
    },
}
