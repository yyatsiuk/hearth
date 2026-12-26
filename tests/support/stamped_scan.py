"""A small colour scan of invented text with a round stamp, whose words OCR does not read."""

import io
import math

from PIL import Image, ImageDraw, ImageFont

STAMP = "PAID IN FULL * SEVEN CROWNS SHORT * "
STAMP_COLOUR = (190, 20, 20)
_SIZE = (1240, 1754)  # A4 at 150 dpi.
_RADIUS = 200


def _seal() -> Image.Image:
    """The words run around a ring, each letter turned its own way, as on a rubber stamp."""
    side = 2 * _RADIUS + 120
    seal = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    ink = ImageDraw.Draw(seal)
    for edge in (8, 110):
        ink.ellipse((edge, edge, side - edge, side - edge), outline=STAMP_COLOUR, width=6)
    font = ImageFont.load_default(44)
    for index, letter in enumerate(STAMP):
        turn = 360 * index / len(STAMP)
        tile = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(tile).text((32, 32), letter, fill=STAMP_COLOUR, font=font, anchor="mm")
        tile = tile.rotate(-turn, expand=True, resample=Image.Resampling.BICUBIC)
        x = side / 2 + _RADIUS * math.sin(math.radians(turn))
        y = side / 2 - _RADIUS * math.cos(math.radians(turn))
        seal.alpha_composite(tile, (int(x - tile.width / 2), int(y - tile.height / 2)))
    return seal


def _page(number: int, stamped: bool) -> Image.Image:
    page = Image.new("RGB", _SIZE, (250, 248, 240))
    draw = ImageDraw.Draw(page)
    font = ImageFont.load_default(34)
    lines = (
        f"Orchard ledger, sheet {number}",
        "",
        "The lower orchard gave forty crates of pears and nine of",
        "quinces. The gate by the mill was mended before the frost,",
        f"and the carter was paid {number}40 crowns for the season.",
    )
    for row, line in enumerate(lines):
        draw.text((120, 160 + 60 * row), line, fill=(30, 30, 40), font=font)
    if stamped:
        seal = _seal()
        page.paste(seal, (560, 800), seal)
    return page


def stamped_scan(pages: int = 3, stamped: int = 2) -> bytes:
    """A PDF of `pages` images; the page at position `stamped` (from 1) carries the stamp."""
    images = [_page(n, n == stamped) for n in range(1, pages + 1)]
    out = io.BytesIO()
    images[0].save(out, "PDF", resolution=150, save_all=True, append_images=images[1:])
    return out.getvalue()
