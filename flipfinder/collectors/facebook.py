"""Facebook Marketplace via an Apify actor (public listings; never the user's own account).

Uses Apify's free plan ($5 of credit a month, no card). The actor's "only new listings"
mode means a run with nothing new costs ~$0.00005, and each new listing ~$0.0015, so
checking every 30 minutes stays well inside the free credit.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone

import requests

from ..config import env
from ..models import Listing
from .base import Collector, parse_price

log = logging.getLogger(__name__)
API = "https://api.apify.com/v2"


class FacebookCollector(Collector):
    name = "facebook"
    paid = True  # uses Apify credit (free plan): paused if the monthly cap is reached

    def __init__(self, cfg, db, geo=None):
        super().__init__(cfg, db)
        self.geo = geo

    def _headers(self) -> dict:
        token = env("APIFY_TOKEN")
        if not token:
            raise RuntimeError("APIFY_TOKEN missing (Apify free account token)")
        return {"Authorization": f"Bearer {token}"}

    def _input(self, keyword: str, lat: float, lon: float) -> dict:
        s = self.settings
        return {
            "searchKeyword": keyword,
            "latitude": lat,
            "longitude": lon,
            "radiusKm": int(round(float(self.cfg["radius_miles"]) * 1.609)),
            "maxPrice": int(self.cfg["max_buy_price"]),
            "sortBy": "creation_time_descend",
            "daysSinceListed": "1",
            "strictFiltering": True,
            "maxPagesPerUrl": int(s.get("max_pages", 1)),
            "getListingDetails": True,     # needed for the description
            "getAllListingPhotos": False,
            "onlyNewListings": True,       # only pay for listings not seen before
            # Apify remembers seen listings in this store. Live runs and test runs use different
            # stores, so testing on the laptop never hides a listing from the live alerts.
            "cacheStorageId": s.get("cache_prefix", "flipfinder-fb-") + re.sub(r"[^a-z0-9]+", "-", keyword.lower()),
            "proxy": {"useApifyProxy": True, "apifyProxyCountry": "GB"},
        }

    def collect(self) -> list[Listing]:
        if self.geo is None:
            raise RuntimeError("Facebook collector needs the home location")
        lat, lon, _ = self.geo.home()
        actor = self.settings.get("actor_id", "curious_coder/facebook-marketplace").replace("/", "~")
        keywords = self.settings.get("search_terms") or ["washing machine", "tumble dryer"]
        # Start every search at once, then collect the results.
        runs = []
        for kw in keywords:
            r = requests.post(f"{API}/acts/{actor}/runs", params={"timeout": 600}, headers=self._headers(),
                              json=self._input(kw, lat, lon), timeout=60)
            if not r.ok:
                raise RuntimeError(f"Apify returned {r.status_code}: {r.text[:300]}")
            runs.append(r.json()["data"])
        out: dict[str, Listing] = {}
        deadline = time.time() + 600
        usd = 0.0
        for run in runs:
            while run["status"] in ("READY", "RUNNING") and time.time() < deadline:
                run = requests.get(f"{API}/actor-runs/{run['id']}", params={"waitForFinish": 60},
                                   headers=self._headers(), timeout=90).json()["data"]
            usd += float(run.get("usageTotalUsd") or 0)
            if run["status"] != "SUCCEEDED":
                log.warning("Facebook run %s ended %s", run["id"], run["status"])
            items = requests.get(f"{API}/datasets/{run['defaultDatasetId']}/items", params={"clean": "true"},
                                 headers=self._headers(), timeout=120).json() or []
            for it in items:
                listing = self._to_listing(it)
                if listing:
                    out[listing.id] = listing
        self.db.add_spend("apify_facebook", usd * float(self.cfg.section("budget").get("usd_to_gbp", 0.79)))
        return list(out.values())

    def _to_listing(self, it: dict) -> Listing | None:
        if not it.get("id") or it.get("is_sold") or it.get("is_pending") or it.get("isBroadMatch"):
            return None
        price = (it.get("listing_price") or {}).get("amount")
        loc = it.get("location") or {}
        loc_text = it.get("location_text")
        if isinstance(loc_text, dict):
            loc_text = loc_text.get("text")
        desc = it.get("redacted_description") or it.get("description") or ""
        if isinstance(desc, dict):
            desc = desc.get("text") or ""
        posted = None
        if it.get("creation_time"):
            posted = datetime.fromtimestamp(int(it["creation_time"]), tz=timezone.utc)
        photo = it.get("primary_listing_photo_url") or ((it.get("primary_listing_photo") or {}).get("image") or {}).get("uri")
        return Listing(
            source="facebook",
            id=str(it["id"]),
            url=it.get("listingUrl") or f"https://www.facebook.com/marketplace/item/{it['id']}/",
            title=it.get("marketplace_listing_title") or it.get("custom_title") or "",
            description=str(desc)[:4000],
            price=parse_price(price),
            location=str(loc_text or ""),
            posted_at=posted,
            photos=[photo] if photo else [],
            lat=loc.get("latitude"),
            lon=loc.get("longitude"),
        )
