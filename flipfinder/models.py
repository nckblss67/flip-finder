"""Shared data shapes."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone


def aware(dt: datetime | None) -> datetime | None:
    """Treat dates with no timezone as UTC, so they can be compared safely."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass
class Listing:
    """Every collector returns this shape."""
    source: str
    id: str
    url: str
    title: str
    description: str = ""
    price: float | None = None           # buy price (current bid for auctions)
    location: str = ""                   # postcode, town or area as the listing gives it
    distance_miles: float | None = None  # as reported by the site, if any
    posted_at: datetime | None = None
    photos: list[str] = field(default_factory=list)
    # Optional extras
    lat: float | None = None
    lon: float | None = None
    is_auction: bool = False
    auction_ends_at: datetime | None = None
    seller_type: str | None = None       # "private" / "trade" if known
    site_condition: str | None = None    # e.g. eBay "For parts or not working"
    extra: dict = field(default_factory=dict)  # site-specific hints, e.g. {"category_type": ..., "brand": ...}

    @property
    def key(self) -> str:
        return f"{self.source}:{self.id}"

    @property
    def text(self) -> str:
        return f"{self.title}\n{self.description}"

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("posted_at", "auction_ends_at"):
            if d[k]:
                d[k] = d[k].isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Listing":
        d = dict(d)
        for k in ("posted_at", "auction_ends_at"):
            if d.get(k) and isinstance(d[k], str):
                d[k] = aware(datetime.fromisoformat(d[k].replace("Z", "+00:00")))
        known = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class Vetting:
    type: str = "not_appliance"
    brand: str = ""
    model: str = ""
    capacity_kg: float | None = None
    approx_age_years: float | None = None
    freestanding: bool = True
    condition: str = "unknown"
    red_flags: list[str] = field(default_factory=list)
    confidence: float = 0.0
    working_quote: str = ""   # short quote from the ad backing up "working", for the alert


@dataclass
class Trip:
    one_way_miles: float
    one_way_minutes: float
    round_trip_miles: float
    round_trip_minutes: float
    estimated: bool          # True when routing failed and we used straight line x factor
    place: str = ""          # human-readable place name for the alert


@dataclass
class Deal:
    listing: Listing
    vetting: Vetting
    trip: Trip
    tier: str
    resale: float
    diesel: float
    cleaning: float
    fee: float
    profit: float
    required_profit: float
    roi: float
    max_bid: float | None = None   # auctions only
    alert_id: int | None = None
