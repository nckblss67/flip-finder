"""/check: profit maths for a listing you found yourself (e.g. on Facebook Marketplace).

Usage in Telegram:
    /check 45 Durham, Bosch washing machine 8kg
    /check 30 NE9 5AB, Hotpoint tumble dryer
    /check free Sunderland, Beko washer
Price first, then the place (town or postcode), a comma, then what it is.
"""
from __future__ import annotations

import re

from .filters import find_reject_phrase, guess_brand, guess_type
from .models import Listing
from .profit import profit_breakdown, resale_estimate
from .vetting import rule_vet

USAGE = ("Send: /check <price> <town or postcode>, <what it is>\n"
         "e.g. /check 45 Durham, Bosch washing machine 8kg")
TYPE_NAMES = {"washing_machine": "washing machine", "tumble_dryer": "tumble dryer", "washer_dryer": "washer dryer"}


def parse_check(args: str):
    m = re.match(r"\s*(free|£?\d+(?:\.\d+)?)\s+(.+)$", args, re.I)
    if not m:
        return None
    price = 0.0 if m.group(1).lower() == "free" else float(m.group(1).lstrip("£"))
    rest = m.group(2)
    if "," in rest:
        place, desc = [x.strip() for x in rest.split(",", 1)]
    else:
        words = rest.split()
        place, desc = words[0], " ".join(words[1:])
    return price, place, desc


def quote(cfg, geo, min_profit: float, args: str) -> str:
    parsed = parse_check(args)
    if not parsed:
        return USAGE
    price, place, desc = parsed
    listing = Listing(source="manual", id="check", url="", title=desc, description=desc, price=price, location=place)
    trip = geo.trip_to(listing)
    if trip is None:
        return f"Couldn't find '{place}'. Try a town name or postcode.\n\n{USAGE}"
    v = rule_vet(listing, cfg)
    appliance = guess_type(desc) or "washing_machine"
    brand = guess_brand(desc, cfg.known_brands()) or ""
    tier = cfg.tier_for_brand(brand)
    resale = resale_estimate(cfg, appliance, tier, v.approx_age_years, v.capacity_kg)
    bd = profit_breakdown(cfg, resale, price, trip.round_trip_miles, trip.one_way_miles, min_profit)

    verdict = "🟢 Worth it" if bd["profit"] >= bd["required_profit"] else "🔴 Not worth it"
    lines = [
        f"{verdict}: £{bd['profit']:.0f} profit after diesel",
        f"{(brand + ' ') if brand else ''}{TYPE_NAMES[appliance]} ({tier} tier)"
        + ("" if guess_type(desc) else ", assumed washing machine"),
        f"💷 Buy £{price:.0f} → sell ~£{resale:.0f} · diesel £{bd['diesel']:.2f} "
        f"({trip.round_trip_miles:.1f} mi round trip, {trip.one_way_minutes:.0f} min each way"
        + (", estimated" if trip.estimated else "") + f") · cleaning £{bd['cleaning']:.0f}",
        f"📈 Needs £{bd['required_profit']:.0f} at this distance · pay up to £{max(0, bd['max_buy']):.0f}",
    ]
    if trip.one_way_minutes > float(cfg["max_drive_minutes"]):
        lines.append(f"⚠️ {trip.one_way_minutes:.0f} min drive, over your {cfg['max_drive_minutes']} min limit")
    hit = find_reject_phrase(desc, cfg.get("reject_phrases") or [])
    if hit:
        lines.append(f"⚠️ Mentions '{hit}'")
    return "\n".join(lines)
