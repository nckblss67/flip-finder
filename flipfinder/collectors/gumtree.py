"""Gumtree, read directly from its public search pages (free: no login, no Apify).

Each search page carries its listings as JSON in `window.clientData`, including the
seller's postcode, the posting time, photos and seller type. We fetch one page per
category every few minutes, newest first, and only look closer at listings that pass
the cheap checks.
"""
from __future__ import annotations

import json
import logging
import random
import re
import time
import urllib.parse
from datetime import datetime, timezone

import requests

from ..models import Listing
from .base import Collector, parse_price

log = logging.getLogger(__name__)

BASE = "https://www.gumtree.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0 Safari/537.36",
    "Accept-Language": "en-GB,en;q=0.9",
}
CLIENT_DATA = re.compile(r'window\.clientData\s*=\s*"([^"]+)"')
GUMTREE_RADII = [0, 1, 3, 5, 10, 15, 30, 50, 75, 100, 150, 250, 500]
CATEGORY_TYPES = {"washing-machines": "washing_machine", "tumble-dryers": "tumble_dryer"}


def gumtree_radius(miles) -> str:
    """Gumtree only accepts fixed radii; use the smallest one that covers ours (drive-time cap trims the rest)."""
    for r in GUMTREE_RADII:
        if r >= float(miles):
            return str(r)
    return "1000"


def client_data(html: str) -> dict | None:
    m = CLIENT_DATA.search(html)
    if not m:
        return None
    try:
        return json.loads(urllib.parse.unquote(m.group(1)))
    except ValueError:
        return None


def _find_key(o, key):
    """First value for `key` anywhere in nested dicts/lists."""
    if isinstance(o, dict):
        if key in o:
            return o[key]
        for v in o.values():
            r = _find_key(v, key)
            if r is not None:
                return r
    elif isinstance(o, list):
        for v in o:
            r = _find_key(v, key)
            if r is not None:
                return r
    return None


class GumtreeCollector(Collector):
    name = "gumtree"
    paid = False

    def __init__(self, cfg, db):
        super().__init__(cfg, db)
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    def _get(self, url: str, params: dict | None = None) -> str:
        r = self.session.get(url, params=params, timeout=30)
        if r.status_code in (403, 429):
            raise RuntimeError(f"Gumtree refused the request ({r.status_code}); will try again next cycle")
        r.raise_for_status()
        return r.text

    def collect(self) -> list[Listing]:
        out: dict[str, Listing] = {}
        categories = self.settings.get("categories") or list(CATEGORY_TYPES)
        pages = int(self.settings.get("pages_per_category", 1))
        for cat in categories:
            for page in range(1, pages + 1):
                params = {
                    "search_category": cat,
                    "search_location": self.cfg["home_postcode"],
                    "distance": gumtree_radius(self.cfg["radius_miles"]),
                    "max_price": int(self.cfg["max_buy_price"]),
                    "sort": "date",
                }
                if page > 1:
                    params["page"] = page
                try:
                    html = self._get(f"{BASE}/search", params)
                except requests.RequestException as e:
                    log.warning("Gumtree %s page %d failed: %s", cat, page, e)
                    break
                data = client_data(html)
                ads = _find_key(data, "searchAds") if data else None
                if ads is None:
                    log.warning("Gumtree page layout changed: no listings found for %s", cat)
                    break
                for ad in ads:
                    listing = self._to_listing(ad, cat)
                    if listing:
                        out[listing.id] = listing
                time.sleep(random.uniform(2, 5))  # be gentle
        return list(out.values())

    def _to_listing(self, ad: dict, category: str) -> Listing | None:
        if ad.get("status", "LIVE") != "LIVE" or not ad.get("id"):
            return None
        attrs = {a.get("key"): a.get("value") for a in ad.get("attributes") or []}
        town = ad.get("location") or ""
        postcode = ad.get("adPostCode") or ""
        photos = [ad.get("imageUrl")] + list(ad.get("additionalImageUrls") or [])
        seller = (attrs.get("seller_type") or "").lower()
        posted = None
        if ad.get("date"):
            posted = datetime.fromtimestamp(int(ad["date"]) / 1000, tz=timezone.utc)
        brand = attrs.get("appliance_brand")
        return Listing(
            source="gumtree",
            id=str(ad["id"]),
            url=BASE + (ad.get("path") or f"/p/{ad['id']}"),
            title=ad.get("title") or "",
            description=ad.get("shortDescription") or "",
            price=parse_price(ad.get("price")),
            # Postcode first (precise), then the town for the alert text.
            location=f"{postcode} {town}".strip(),
            distance_miles=parse_price(ad.get("distance")),
            posted_at=posted,
            photos=[p for p in photos if p],
            seller_type="trade" if (seller == "trade" or ad.get("proAccount")) else ("private" if seller else None),
            site_condition=attrs.get("common_for_sale_condition"),
            extra={"category_type": CATEGORY_TYPES.get(category),
                   "brand": brand if brand and brand.lower() != "other" else None},
        )

    def enrich(self, listing: Listing) -> Listing:
        """Fetch the ad page for the full description (search pages only show the first ~250 characters)."""
        try:
            html = self._get(listing.url)
        except (requests.RequestException, RuntimeError) as e:
            log.info("Gumtree ad page failed for %s: %s", listing.id, e)
            return listing
        data = client_data(html)
        desc = None
        if data:
            for key in ("description", "adDescription"):
                v = _find_key(data, key)
                if isinstance(v, str) and len(v) > len(listing.description):
                    desc = v
                    break
        if desc is None:
            m = re.search(r'"description"\s*:\s*"((?:[^"\\]|\\.)*)"', html)
            if m:
                try:
                    v = json.loads(f'"{m.group(1)}"')
                    if len(v) > len(listing.description):
                        desc = v
                except ValueError:
                    pass
        if desc:
            listing.description = re.sub(r"<[^>]+>", " ", desc)[:4000]
        return listing
