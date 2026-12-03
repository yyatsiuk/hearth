"""Active salvage inventory, individual public archive appearances and source coverage."""

from hearth.offers.cars.contracts import Provider
from hearth.offers.cars.enthusiast._provider import AuctionSource

from ._lots import AUTOAUCTIONHISTORY, BIDCARS, COPART, IAA

PROVIDERS: tuple[Provider, ...] = (
    COPART,
    IAA,
    BIDCARS,
    AUTOAUCTIONHISTORY,
    AuctionSource("statvin", "stat.vin", ((r"/cars/[A-HJ-NPR-Za-hj-npr-z0-9]{17}/?", "record"),)),
    AuctionSource("bidfax", "en.bidfax.info", ((r"/", "record"),)),
    AuctionSource("bidhistory", "en.bidhistory.org", ((r"/", "record"),)),
    AuctionSource(
        "salvagesale",
        "www.salvagesale.com",
        ((r"/jsp/s/search\.ips\?mode=closed", "record"),),
    ),
    AuctionSource("salvagebid", "www.salvagebid.com", ((r"/auction-results/?", "record"),)),
    AuctionSource("abetter", "abetter.bid", ((r"/en/sold-cars/?", "record"),)),
)
