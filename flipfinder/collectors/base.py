from __future__ import annotations

import re

from ..models import Listing


class Collector:
    name = "base"
    paid = False   # True if each run costs money (paused when the monthly cap is hit)

    def __init__(self, cfg, db):
        self.cfg = cfg
        self.db = db
        self.settings = cfg.source(self.name)

    @property
    def interval_minutes(self) -> float:
        return float(self.settings.get("interval_minutes", 5))

    def collect(self) -> list[Listing]:
        raise NotImplementedError

    def enrich(self, listing: Listing) -> Listing:
        """Fetch extra detail (e.g. full description) only for listings that passed the cheap checks."""
        return listing


def parse_price(value) -> float | None:
    """'£45', '45.00', 'Free', 45 -> float. None if unknown."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().lower()
    if not s:
        return None
    if "free" in s:
        return 0.0
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)", s)
    if not m:
        return None
    return float(m.group(1).replace(",", ""))
