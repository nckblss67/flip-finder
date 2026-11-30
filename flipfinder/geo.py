"""Where is the seller, and how far is the round trip?"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import time

import requests

from .config import env
from .models import Trip

log = logging.getLogger(__name__)

UA = {"User-Agent": "FlipFinder/1.0 (personal appliance search tool)"}
FULL_PC = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.I)
OUTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)(?=\s|\*|$|,)", re.I)
METERS_PER_MILE = 1609.344


def haversine_miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))


class Geo:
    def __init__(self, cfg, db, offline: bool = False):
        self.cfg = cfg
        self.db = db
        self.offline = offline
        self._last_nominatim = 0.0
        self._home = None

    # ---------- geocoding ----------
    def home(self) -> tuple[float, float, str]:
        if self._home is None:
            # Not cached: the saved memory must not contain the home postcode.
            hit = self.geocode(self.cfg["home_postcode"], cache=False)
            if hit is None:
                if self.offline:
                    hit = (54.9496, -1.5641, "Home")  # fixed point for the offline tests only
                else:
                    raise RuntimeError(f"Could not find home postcode {self.cfg['home_postcode']}")
            self._home = hit
        return self._home

    def geocode(self, text: str, cache: bool = True) -> tuple[float, float, str] | None:
        """Postcode, outcode or town name -> (lat, lon, place name)."""
        q = (text or "").strip()
        if not q:
            return None
        if not cache:
            if self.offline:
                return None
            try:
                return self._geocode_live(q)
            except requests.RequestException as e:
                log.info("Geocode failed for %r: %s", q, e)
                return None
        key = q.lower()
        cached = self.db.geocache_get(key)
        if cached:
            return (cached["lat"], cached["lon"], cached["place"]) if cached["lat"] is not None else None
        if self.offline:
            return None
        result = None
        try:
            result = self._geocode_live(q)
        except requests.RequestException as e:
            log.info("Geocode failed for %r: %s", q, e)
            return None  # don't cache network failures
        self.db.geocache_put(key, *(result or (None, None, "")))
        return result

    def _geocode_live(self, q: str):
        m = FULL_PC.search(q)
        if m:
            pc = f"{m.group(1)}{m.group(2)}".upper()
            r = requests.get(f"https://api.postcodes.io/postcodes/{pc}", timeout=10)
            if r.ok:
                res = r.json()["result"]
                place = res.get("admin_ward") or res.get("parish") or res.get("admin_district") or pc
                return res["latitude"], res["longitude"], place
        m = OUTCODE.match(q.strip())
        if m:
            r = requests.get(f"https://api.postcodes.io/outcodes/{m.group(1).upper()}", timeout=10)
            if r.ok and r.json().get("result"):
                res = r.json()["result"]
                districts = res.get("admin_district") or []
                place = (" ".join(q.split()[1:]) or (districts[0] if districts else m.group(1).upper()))
                return res["latitude"], res["longitude"], place.strip() or m.group(1).upper()
            rest = " ".join(q.split()[1:])
            if rest:
                return self._geocode_live(rest)
        # Town / area name
        name = re.sub(r"\s+", " ", q).strip()
        r = requests.get("https://api.postcodes.io/places", params={"q": name.split(",")[0], "limit": 10}, timeout=10)
        if r.ok:
            cands = [res for res in r.json().get("result") or []
                     if res.get("country") in ("England", "Scotland", "Wales") and res.get("latitude")]
            if cands:
                # Same name in two places (e.g. Washington, Tyne & Wear vs West Sussex): take the nearest.
                hlat, hlon, _ = self.home()
                best = min(cands, key=lambda c: haversine_miles((hlat, hlon), (c["latitude"], c["longitude"])))
                return best["latitude"], best["longitude"], best.get("name_1") or name
        wait = 1.1 - (time.time() - self._last_nominatim)
        if wait > 0:
            time.sleep(wait)
        self._last_nominatim = time.time()
        r = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": name, "countrycodes": "gb", "format": "json", "limit": 1},
            headers=UA,
            timeout=15,
        )
        if r.ok and r.json():
            res = r.json()[0]
            return float(res["lat"]), float(res["lon"]), name.split(",")[0]
        return None

    # ---------- routing ----------
    def trip_to(self, listing) -> Trip | None:
        home_lat, home_lon, _ = self.home()
        if listing.lat is not None and listing.lon is not None:
            dest = (listing.lat, listing.lon, (listing.location or "").split(",")[0])
        else:
            dest = self.geocode(listing.location)
        if dest is None:
            return None
        lat, lon, place = dest
        one_way = self._route((home_lat, home_lon), (lat, lon))
        if one_way is None:
            straight = haversine_miles((home_lat, home_lon), (lat, lon))
            miles = straight * float(self.cfg.section("routing").get("fallback_factor", 1.3))
            minutes = miles / float(self.cfg.section("routing").get("fallback_speed_mph", 30)) * 60
            estimated = True
        else:
            miles, minutes = one_way
            estimated = False
        return Trip(
            one_way_miles=miles,
            one_way_minutes=minutes,
            round_trip_miles=miles * 2,
            round_trip_minutes=minutes * 2,
            estimated=estimated,
            place=place or listing.location,
        )

    def _route(self, a, b) -> tuple[float, float] | None:
        # Hashed, so the saved memory doesn't reveal the home location.
        key = hashlib.sha256(f"{a[0]:.3f},{a[1]:.3f}>{b[0]:.3f},{b[1]:.3f}".encode()).hexdigest()[:24]
        cached = self.db.routecache_get(key)
        if cached:
            return cached["miles"], cached["minutes"]
        if self.offline:
            return None
        result = self._ors(a, b) or self._osrm(a, b)
        if result:
            self.db.routecache_put(key, *result)
        return result

    def _ors(self, a, b):
        key = env("ORS_API_KEY")
        if not key:
            return None
        try:
            r = requests.get(
                "https://api.openrouteservice.org/v2/directions/driving-car",
                params={"api_key": key, "start": f"{a[1]},{a[0]}", "end": f"{b[1]},{b[0]}"},
                timeout=15,
            )
            r.raise_for_status()
            s = r.json()["features"][0]["properties"]["summary"]
            return s["distance"] / METERS_PER_MILE, s["duration"] / 60
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            log.info("OpenRouteService failed: %s", e)
            return None

    def _osrm(self, a, b):
        try:
            r = requests.get(
                f"https://router.project-osrm.org/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}",
                params={"overview": "false"},
                headers=UA,
                timeout=15,
            )
            r.raise_for_status()
            route = r.json()["routes"][0]
            return route["distance"] / METERS_PER_MILE, route["duration"] / 60
        except (requests.RequestException, KeyError, IndexError, ValueError) as e:
            log.info("OSRM failed: %s", e)
            return None
