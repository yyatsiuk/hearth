"""Small old-office files built in memory: a compound file, a Word 97 one and a PowerPoint one."""

import struct

END, FREE, FATSECT = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD


def compound(streams: dict[str, bytes]) -> bytes:
    """Version 3, 512-byte sectors; every stream is in ordinary sectors (cutoff 0)."""
    sectors: list[bytes] = []
    fat: list[int] = []

    def add(data: bytes) -> int:
        if not data:
            return END
        start = len(sectors)
        count = (len(data) + 511) // 512
        sectors.extend(data[i * 512 : (i + 1) * 512].ljust(512, b"\0") for i in range(count))
        fat.extend([*range(start + 1, start + count), END])
        return start

    def entry(name: str, kind: int, right: int, child: int, start: int, size: int) -> bytes:
        text = name.encode("utf-16-le")
        head = text.ljust(64, b"\0") + struct.pack("<HBB", len(text) + 2, kind, 1)
        head += struct.pack("<3I", FREE, right, child)
        return head.ljust(116, b"\0") + struct.pack("<IQ", start, size)

    entries = []
    for number, (name, data) in enumerate(streams.items(), 1):
        right = number + 1 if number < len(streams) else FREE
        entries.append(entry(name, 2, right, FREE, add(data), len(data)))
    root = entry("Root Entry", 5, FREE, 1 if streams else FREE, END, 0)
    directory = add(b"".join([root, *entries]))
    table = len(sectors)
    count = 1
    while count * 128 < len(sectors) + count:
        count += 1
    fat += [FATSECT] * count
    packed = struct.pack(f"<{len(fat)}I", *fat).ljust(count * 512, b"\xff")
    sectors.extend(packed[i * 512 : (i + 1) * 512] for i in range(count))
    header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16)
    header += struct.pack("<5H", 62, 3, 0xFFFE, 9, 6) + bytes(6)
    header += struct.pack("<9I", 0, count, directory, 0, 0, END, 0, END, 0)
    places = [*range(table, table + count), *[FREE] * (109 - count)]
    header += struct.pack("<109I", *places)
    return header + b"".join(sectors)


def word(
    pieces: list[tuple[str, bool]],
    paragraphs: dict[int, tuple[int, bytes]] | None = None,
    flags: int = 0x0200,
) -> bytes:
    """A .doc: `pieces` are (text, stored in 8 bits); `paragraphs` gives, by the number of a
    paragraph mark, its style index and property bytes (sprms)."""
    text_at = 0x800
    stored, cps, pcds, marks = bytearray(), [0], [], []
    for text, narrow in pieces:
        at = text_at + len(stored)
        codec, width = ("cp1252", 1) if narrow else ("utf-16-le", 2)
        marks += [at + i * width for i, char in enumerate(text) if char in "\r\x07"]
        stored += text.encode(codec)
        fc = (at * 2) | 0x40000000 if narrow else at
        pcds.append(struct.pack("<HIH", 0, fc, 0))
        cps.append(cps[-1] + len(text))
    main = bytearray(bytes(text_at) + stored)
    main += bytes(-len(main) % 512)

    # One paragraph-property page per 8 paragraphs, each paragraph ending after its mark.
    ends = [mark + 1 for mark in marks]
    pages, bounds = [], [text_at]
    for first in range(0, len(ends), 8):
        chunk = ends[first : first + 8]
        page = bytearray(512)
        starts = [bounds[-1] if first == 0 else ends[first - 1], *chunk]
        struct.pack_into(f"<{len(starts)}I", page, 0, *starts)
        free = 510
        for index, _ in enumerate(chunk):
            istd, sprms = (paragraphs or {}).get(first + index, (0, b""))
            grp = struct.pack("<H", istd) + sprms
            grp += b"\0" if len(grp) % 2 == 0 else b""
            papx = bytes([(len(grp) + 1) // 2]) + grp  # cb * 2 - 1 bytes follow
            free = (free - len(papx)) // 2 * 2
            page[free : free + len(papx)] = papx
            page[len(starts) * 4 + index * 13] = free // 2
        page[511] = len(chunk)
        pages.append(bytes(page))
        bounds.append(chunk[-1])
    first_page = len(main) // 512
    main += b"".join(pages)

    plc = struct.pack(f"<{len(cps)}I", *cps) + b"".join(pcds)
    clx = b"\x02" + struct.pack("<I", len(plc)) + plc
    bte = struct.pack(f"<{len(bounds)}I", *bounds)
    bte += struct.pack(f"<{len(pages)}I", *range(first_page, first_page + len(pages)))
    table = clx + bte

    struct.pack_into("<2H", main, 0, 0xA5EC, 0x00C1)
    struct.pack_into("<H", main, 10, flags)
    struct.pack_into("<H", main, 32, 14)
    struct.pack_into("<H", main, 62, 22)
    struct.pack_into("<I", main, 64 + 3 * 4, cps[-1])  # ccpText
    struct.pack_into("<H", main, 152, 93)
    struct.pack_into("<2I", main, 154 + 13 * 8, len(clx), len(bte))
    struct.pack_into("<2I", main, 154 + 33 * 8, 0, len(clx))
    name = "1Table" if flags & 0x0200 else "0Table"
    return compound({"WordDocument": bytes(main), name: table})


def record(kind: int, data: bytes, instance: int = 0, container: bool = False) -> bytes:
    return struct.pack("<HHI", (instance << 4) | (15 if container else 0), kind, len(data)) + data


def powerpoint(slides: list[tuple[list[tuple[int, str]], str]], token: int = 0xE391C05F) -> bytes:
    """A .ppt: each slide is its (text type, text) boxes and its speaker notes."""

    def texts(boxes: list[tuple[int, str]]) -> bytes:
        out = b""
        for kind, text in boxes:
            atom = record(0x0FA8, text.encode("latin-1")) if text.isascii() else b""
            out += record(0x0F9F, struct.pack("<I", kind))
            out += atom or record(0x0FA0, text.encode("utf-16-le"))
        return out

    def drawing(content: bytes) -> bytes:
        return record(0x040C, record(0xF00D, content, container=True), container=True)

    stream, offsets = bytearray(), {}

    def put(number: int, data: bytes) -> None:
        offsets[number] = len(stream)
        stream.extend(data)

    listed, noted = b"", b""
    for index, (boxes, notes) in enumerate(slides):
        slide_id, persist = 256 + index, 2 + index
        # The first box is kept in the document's outline, and the slide refers to it.
        listed += record(0x03F3, struct.pack("<IIiII", persist, 0, 1, slide_id, 0))
        listed += texts(boxes[:1])
        inside = record(0x0F9E, struct.pack("<I", 0)) + texts(boxes[1:])
        put(persist, record(0x03EE, drawing(inside), container=True))
        if notes:
            number = 100 + index
            noted += record(0x03F3, struct.pack("<IIiII", number, 0, 1, 900 + index, 0))
            body = record(0x03F1, struct.pack("<IHH", slide_id, 0, 0))
            body += drawing(texts([(2, notes)]))
            put(number, record(0x03F0, body, container=True))
    lists = record(0x0FF0, listed, 0, container=True) + record(0x0FF0, noted, 2, container=True)
    put(1, record(0x03E8, lists, container=True))
    persisted = b"".join(struct.pack("<II", (1 << 20) | n, at) for n, at in offsets.items())
    directory_at = len(stream)
    stream += record(0x1772, persisted)
    edit_at = len(stream)
    stream += record(0x0FF5, struct.pack("<IHBBIII", 256, 0, 0, 3, 0, directory_at, 1))
    user = record(0x0FF6, struct.pack("<III", 20, token, edit_at))
    return compound({"Current User": user, "PowerPoint Document": bytes(stream)})
