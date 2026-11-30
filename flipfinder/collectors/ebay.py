"""eBay Browse API collector (app-only token: no user login)."""
from __future__ import annotations

import html
import logging
import re
import time
from datetime import datetime, timedelta, timezone

import requests

from ..config import env
from ..models import Listing
from .base import Collector

log = logging.getLogger(__name__)

API = "https://api.ebay.com"
MARKETPLACE = "EBAY_GB"
UK_CATEGORY_TREE = "3"
CATEGORY_QUERIES = {
    "washing machine": "washing machine",
    "tumble dryer": "tumble dryer",
    "washer dryer": "washer dryer",
}
PARTS_CONDITION_IDS = {"7000"}  # "For parts or not working"


class EbayCollector(Collector):
    name = "ebay"
    paid = False

    def __init__(self, cfg, db):
        super().__init__(cfg, db)
        self._token: str | None = None
        self._token_expires = 0.0

    # ---- auth ----
    def _auth(self) -> str:
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        cid, secret = env("EBAY_CLIENT_ID"), env("EBAY_CLIENT_SECRET")
        if not cid or not secret:
            raise RuntimeError("EBAY_CLIENT_ID / EBAY_CLIENT_SECRET missing from .env")
        r = requests.post(
            f"{API}/identity/v1/oauth2/token",
            auth=(cid, secret),
            data={"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"},
            timeout=20,
        )
        r.raise_for_status()
        j = r.json()
        self._token = j["access_token"]
        self._token_expires = time.time() + int(j.get("expires_in", 7200))
        return self._token

    def _get(self, path: str, params: dict | None = None) -> dict:
        r = requests.get(
            f"{API}{path}",
            params=params,
            headers={
                "Authorization": f"Bearer {self._auth()}",
                "X-EBAY-C-MARKETPLACE-ID": MARKETPLACE,
                "X-EBAY-C-ENDUSERCTX": "contextualLocation=country=GB,zip="
                + self.cfg["home_postcode"].replace(" ", ""),
            },
            timeout=30,
        )
        r.raise_for_status()
        return r.json()

    # ---- categories ----
    def category_ids(self) -> list[str]:
        configured = [str(c) for c in (self.settings.get("category_ids") or [])]
        if configured:
            return configured
        cached = self.db.kv_get("ebay_category_ids")
        if cached:
            return cached
        ids: list[str] = []
        for q in CATEGORY_QUERIES.values():
            try:
                j = self._get(
                    f"/commerce/taxonomy/v1/category_tree/{UK_CATEGORY_TREE}/get_category_suggestions",
                    {"q": q},
                )
            except requests.RequestException as e:
                log.warning("eBay category lookup failed for %r: %s", q, e)
                continue
            for s in j.get("categorySuggestions", []):
                cat = s.get("category", {})
                name = cat.get("categoryName", "").lower()
                # Accept the appliance category itself, not parts/accessories.
                if any(w in name for w in ("washing machine", "tumble dryer", "washer dryer")) and "part" not in name:
                    ids.append(cat["categoryId"])
                    log.info("eBay category for %r: %s (%s)", q, cat.get("categoryName"), cat["categoryId"])
                    break
        ids = sorted(set(ids))
        if ids:
            self.db.kv_set("ebay_category_ids", ids)
        return ids

    # ---- search ----
    def _filter(self) -> str:
        pc = self.cfg["home_postcode"].replace(" ", "")
        options = "FIXED_PRICE|AUCTION" if self.settings.get("include_auctions", True) else "FIXED_PRICE"
        return ",".join([
            f"buyingOptions:{{{options}}}",
            f"price:[..{self.cfg['max_buy_price']}]",
            "priceCurrency:GBP",
            "deliveryOptions:{SELLER_ARRANGED_LOCAL_PICKUP}",
            "pickupCountry:GB",
            f"pickupPostalCode:{pc}",
            f"pickupRadius:{int(self.cfg['radius_miles'])}",
            "pickupRadiusUnit:mi",
        ])

    def collect(self) -> list[Listing]:
        cats = self.category_ids()
        searches: list[dict] = []
        if cats:
            searches = [{"category_ids": c} for c in cats]
        else:
            log.warning("No eBay categories found; falling back to keyword searches.")
            searches = [{"q": q} for q in CATEGORY_QUERIES.values()]

        out: dict[str, Listing] = {}
        max_hours = float(self.settings.get("auction_max_hours_left", 12))
        now = datetime.now(timezone.utc)
        for s in searches:
            params = {**s, "filter": self._filter(), "sort": "newlyListed", "limit": 200}
            try:
                j = self._get("/buy/browse/v1/item_summary/search", params)
            except requests.RequestException as e:
                log.warning("eBay search %s failed: %s", s, e)
                continue
            for it in j.get("itemSummaries", []) or []:
                listing = self._to_listing(it)
                if listing is None:
                    continue
                if listing.is_auction and listing.auction_ends_at:
                    if listing.auction_ends_at - now > timedelta(hours=max_hours):
                        continue  # check again later, nearer the end
                out[listing.id] = listing
        return list(out.values())

    def _to_listing(self, it: dict) -> Listing | None:
        options = it.get("buyingOptions") or []
        is_auction = "AUCTION" in options and "FIXED_PRICE" not in options
        price_obj = it.get("currentBidPrice") if is_auction and it.get("currentBidPrice") else it.get("price")
        price = float(price_obj["value"]) if price_obj and price_obj.get("value") else None
        loc = it.get("itemLocation") or {}
        photos = []
        if (it.get("image") or {}).get("imageUrl"):
            photos.append(it["image"]["imageUrl"])
        photos += [a.get("imageUrl") for a in it.get("additionalImages") or [] if a.get("imageUrl")]
        return Listing(
            source="ebay",
            id=it["itemId"],
            url=it.get("itemWebUrl", ""),
            title=it.get("title", ""),
            description=it.get("shortDescription", "") or "",
            price=price,
            location=" ".join(x for x in (loc.get("postalCode"), loc.get("city")) if x),
            posted_at=_dt(it.get("itemCreationDate")),
            photos=photos,
            is_auction=is_auction,
            auction_ends_at=_dt(it.get("itemEndDate")) if is_auction else None,
            site_condition=("For parts or not working" if str(it.get("conditionId")) in PARTS_CONDITION_IDS
                            else it.get("condition")),
        )

    def enrich(self, listing: Listing) -> Listing:
        """Fetch the full description and photos for one item."""
        try:
            j = self._get(f"/buy/browse/v1/item/{listing.id}")
        except requests.RequestException as e:
            log.info("eBay getItem failed for %s: %s", listing.id, e)
            return listing
        desc = j.get("description") or j.get("shortDescription") or ""
        listing.description = _strip_html(desc)[:4000]
        imgs = [(j.get("image") or {}).get("imageUrl")] + [
            a.get("imageUrl") for a in j.get("additionalImages") or []
        ]
        imgs = [i for i in imgs if i]
        if imgs:
            listing.photos = imgs
        loc = j.get("itemLocation") or {}
        better = " ".join(x for x in (loc.get("postalCode"), loc.get("city")) if x)
        if better:
            listing.location = better
        return listing


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _strip_html(s: str) -> str:
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</p>|</div>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()
