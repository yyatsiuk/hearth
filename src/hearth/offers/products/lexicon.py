"""Word lists the identity and variant rules read; each list says what it is for."""

import re

from hearth.offers.products.contracts import Condition

CONNECTORS = (
    "for",
    "compatible with",
    "compatible",
    "fits",
    "fit",
    "designed for",
    "made for",
    "works with",
    "suitable for",
)
# A word that names a part or add-on rather than the product itself.
PARTS = frozenset(
    "case cover skin sleeve pouch bag earpads earpad pads pad cushion cushions tips eartips "  # noqa: SIM905
    "strap band hook holder mount stand protector film decal sticker cable cord charger "
    "adapter dongle battery batteries filter filters brush refill keyboard folio stylus "
    "pencil guide manual shell grips wrap headband hinge swivel assembly repair gasket "
    "gaskets lid lids liner basket trivet cleanerhead nozzle attachment attachments".split()
)
ADD_ONS = PARTS | frozenset(
    "tag tracker speaker warranty protection care plan applecare accessory accessories kit "  # noqa: SIM905
    "cloth light earbuds headphones bank card software".split()
)
# Earbuds come with their own case ("w/ MagSafe Case"); that is not an add-on.
OWN_CASE = frozenset(("charging", "magsafe", "c", "usbc", "lightning", "wireless"))
BUNDLE = re.compile(r"\bbundle\b|\b\d+\s*items?\b|\b\d+[- ]?pack\b|\bpack of \d+\b", re.I)
CONDITIONS: tuple[tuple[re.Pattern[str], Condition], ...] = (
    (re.compile(r"\bopen[- ]?box\b", re.I), "open box"),
    (re.compile(r"\b(?:refurbished|renewed|restored|reconditioned)\b", re.I), "refurbished"),
    (re.compile(r"\b(?:pre-?owned|used)\b", re.I), "used"),
)
# A tier or size word right after the model names another product ("iPhone 17 Pro",
# "Instant Pot Duo Plus") unless the asked model has it (2026-11-26: an iPhone 17 Pro was
# the lowest "iPhone 17"; Duo Plus and Duo Crisp passed for the Duo).
TIERS = frozenset(
    "pro max plus ultra mini air lite se fe e crisp nova evo gourmet xl".split()  # noqa: SIM905
)
# Version words right after the model are versions of one product (Dyson's Absolute, Extra).
VERSIONS = frozenset(
    "absolute extra complete origin submarine total clean animal fluffy slim motorhead".split()  # noqa: SIM905
)
COLOUR_PHRASES = (
    "platinum silver",
    "midnight blue",
    "navy blue",
    "sky blue",
    "smoky pink",
    "space gray",
    "space grey",
    "rose gold",
    "jet black",
    "midnight black",
)
COLOURS = frozenset(
    "black white silver blue gray grey pink purple green red gold yellow nickel copper sand "  # noqa: SIM905
    "sandstone starlight midnight beige orange brown graphite titanium iron teal champagne "
    "cream lavender sage".split()
)
# A number with a unit is a measure, never a model number or a series: "8000Pa" suction,
# "120Hz", "4K", "5200mAh", "6 quart" (a Roborock Q7 was labelled "8000PA", 2026-11-26).
MEASURE = re.compile(
    r"^\d+(?:[.,]\d+)*(?:pa|kpa|w|kw|v|hz|mah|wh|gb|tb|mb|l|ml|oz|lbs?|ft|cm|mm|ms|db|k|p|g|"
    r"nits|inch|quart|qt)$"
)
# The carriers' names as title words: a carrier before the model is not another product.
CARRIER_WORDS = frozenset(
    "verizon at t mobile tmobile sprint cricket boost straight talk tracfone total wireless "  # noqa: SIM905
    "xfinity spectrum us cellular mint metro by".split()
)
# A phone sold through a carrier is locked to it and often priced by the month.
CARRIER = re.compile(
    r"\b(verizon|at&t|at ?& ?t|t-mobile|tmobile|sprint|cricket|boost mobile|straight talk|"
    r"tracfone|total wireless|xfinity mobile|spectrum(?: mobile| only)|us cellular|mint mobile|"
    r"metro by t-mobile)\b",
    re.I,
)
