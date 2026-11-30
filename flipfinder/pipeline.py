"""One listing in, a Deal or a rejection reason out."""
from __future__ import annotations

import difflib
import logging
import re

from .filters import guess_type, reject_reason_text
from .models import Deal, Listing
from .profit import best_case_resale, profit_breakdown, resale_estimate

log = logging.getLogger(__name__)


class Reject(Exception):
    pass


class Retry(Exception):
    """Temporary failure: don't mark the listing as seen, try again next cycle."""


def _norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (s or "").lower()).strip()


class Pipeline:
    def __init__(self, cfg, db, geo, vetter, collectors: dict | None = None):
        self.cfg = cfg
        self.db = db
        self.geo = geo
        self.vetter = vetter
        self.collectors = collectors or {}
        self._failures: dict[str, int] = {}

    def min_profit(self) -> float:
        return float(self.db.kv_get("min_profit", self.cfg.get("min_profit", 40)))

    def over_budget(self) -> bool:
        cap = float(self.cfg.section("budget").get("monthly_cap_gbp", 0) or 0)
        return cap > 0 and self.db.month_spend() >= cap

    def evaluate(self, listing: Listing) -> Deal:
        """Raise Reject(reason) or Retry, or return a Deal worth alerting."""
        cfg = self.cfg
        if listing.price is None:
            raise Reject("no price")
        if listing.price > float(cfg["max_buy_price"]):
            raise Reject(f"price £{listing.price:.0f} over max £{cfg['max_buy_price']}")

        reason = reject_reason_text(listing, cfg)
        if reason:
            raise Reject(reason)

        trip = self.geo.trip_to(listing)
        if trip is None:
            raise Reject(f"couldn't place location '{listing.location}'")
        if trip.one_way_minutes > float(cfg["max_drive_minutes"]):
            raise Reject(f"{trip.one_way_minutes:.0f} min drive, over {cfg['max_drive_minutes']} min")

        min_profit = self.min_profit()
        best = best_case_resale(cfg, guess_type(listing.title))
        bd = profit_breakdown(cfg, best, listing.price, trip.round_trip_miles, trip.one_way_miles, min_profit)
        if bd["profit"] < bd["required_profit"]:
            raise Reject(f"can't reach £{bd['required_profit']:.0f} even at best resale £{best:.0f}")

        # Worth a closer look: fetch full details, re-check the text, then ask the AI.
        collector = self.collectors.get(listing.source)
        if collector is not None:
            listing = collector.enrich(listing)
            reason = reject_reason_text(listing, cfg)
            if reason:
                raise Reject(reason)

        if self.over_budget():
            raise Reject("monthly budget cap reached, AI vetting skipped")
        try:
            v = self.vetter.vet(listing)
        except Exception as e:
            n = self._failures.get(listing.key, 0) + 1
            self._failures[listing.key] = n
            log.warning("AI vetting failed for %s (attempt %d): %s", listing.key, n, e)
            if n < 3:
                raise Retry() from e
            raise Reject(f"AI vetting failed: {e}")

        if v.type == "not_appliance":
            raise Reject("not a washing machine or dryer (or a wanted/buying ad)")
        if v.condition == "faulty":
            raise Reject("faulty" + (f" ({'; '.join(v.red_flags)})" if v.red_flags else ""))
        if not v.freestanding and not cfg.get("allow_integrated"):
            raise Reject("integrated machine")
        if v.condition in ("working", "likely_working") and v.confidence < float(
                cfg.section("ai").get("min_confidence", 0.4)):
            v.condition = "unknown"
        if v.condition == "unknown" and listing.price > float(cfg.get("unknown_condition_max_price", 15)):
            raise Reject(f"condition unknown and price £{listing.price:.0f} over "
                         f"£{cfg.get('unknown_condition_max_price', 15)}")

        tier = cfg.tier_for_brand(v.brand)
        if v.condition in ("working", "likely_working"):
            self.db.add_comp(listing, v, tier)
        resale = resale_estimate(cfg, v.type, tier, v.approx_age_years, v.capacity_kg)
        if resale <= 0:
            raise Reject(f"no seed price for {v.type}/{tier} in config.yaml")

        bd = profit_breakdown(cfg, resale, listing.price, trip.round_trip_miles, trip.one_way_miles, min_profit)
        if listing.is_auction:
            if bd["max_buy"] < listing.price + 1:
                raise Reject(f"auction: max bid £{bd['max_buy']:.0f} below current bid £{listing.price:.0f}")
        elif bd["profit"] < bd["required_profit"]:
            raise Reject(f"profit £{bd['profit']:.0f} under £{bd['required_profit']:.0f} needed "
                         f"(resale £{resale:.0f}, {trip.one_way_miles:.1f} mi)")

        dup = self._cross_post(listing)
        if dup:
            raise Reject(f"same machine already alerted (#{dup})")

        return Deal(
            listing=listing, vetting=v, trip=trip, tier=tier, resale=resale,
            diesel=bd["diesel"], cleaning=bd["cleaning"], fee=bd["fee"], profit=bd["profit"],
            required_profit=bd["required_profit"], roi=bd["roi"],
            max_bid=bd["max_buy"] if listing.is_auction else None,
        )

    def _cross_post(self, listing: Listing) -> int | None:
        """Same machine on two sites: near-identical title and same price within 24h."""
        t = _norm_title(listing.title)
        for a in self.db.recent_alerts(24):
            if a["source"] == listing.source and a["listing_id"] == listing.id:
                continue
            if a["price"] is not None and listing.price is not None and abs(a["price"] - listing.price) > 0.5:
                continue
            if difflib.SequenceMatcher(None, t, _norm_title(a["title"])).ratio() >= 0.85:
                return a["alert_id"]
        return None
