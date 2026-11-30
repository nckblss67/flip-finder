"""Resale estimate (seed table for stage 1), diesel and profit maths."""
from __future__ import annotations

import math

LITRES_PER_UK_GALLON = 4.546


def resale_estimate(cfg, appliance_type: str, tier: str, age_years: float | None,
                    capacity_kg: float | None) -> float:
    seed = float(((cfg.get("seed_resale_prices") or {}).get(appliance_type) or {}).get(tier) or 0)
    adj = cfg.section("resale_adjustments")
    value = seed
    if age_years is not None and age_years >= float(adj.get("old_age_years", 8)):
        value *= float(adj.get("old_age_multiplier", 0.85))
    if capacity_kg is not None and capacity_kg >= float(adj.get("large_capacity_kg", 9)):
        value *= float(adj.get("large_capacity_multiplier", 1.10))
    step = float(adj.get("round_to", 5)) or 1
    return math.floor(value / step) * step


def best_case_resale(cfg, appliance_type: str | None) -> float:
    """Highest resale we could possibly give this listing, before the AI looks at it."""
    seeds = cfg.get("seed_resale_prices") or {}
    types = [appliance_type] if appliance_type else list(seeds)
    best = max((float(v or 0) for t in types for v in (seeds.get(t) or {}).values()), default=0.0)
    mult = float(cfg.section("resale_adjustments").get("large_capacity_multiplier", 1.10))
    return best * max(mult, 1.0)


def diesel_cost(round_trip_miles: float, mpg: float, price_per_litre: float) -> float:
    if not mpg:
        return 0.0
    litres = round_trip_miles / mpg * LITRES_PER_UK_GALLON
    return litres * price_per_litre


def required_profit(min_profit: float, one_way_miles: float, extra_per_mile: float, free_miles: float = 10) -> float:
    return min_profit + extra_per_mile * max(0.0, one_way_miles - free_miles)


def profit_breakdown(cfg, resale: float, buy_price: float, round_trip_miles: float, one_way_miles: float,
                     min_profit: float) -> dict:
    diesel = diesel_cost(round_trip_miles, float(cfg.get("vehicle_mpg") or 0),
                         float(cfg.get("diesel_price_per_litre") or 0))
    cleaning = float(cfg.get("cleaning_allowance") or 0)
    fee = resale * float(cfg.get("resale_fee_percent") or 0) / 100
    profit = resale - buy_price - diesel - cleaning - fee
    req = required_profit(min_profit, one_way_miles, float(cfg.get("extra_profit_per_mile") or 0),
                          float(cfg.get("free_miles", 10)))
    spent = buy_price + diesel
    roi = profit / spent if spent > 0 else float("inf")
    # Highest price/bid that still leaves the required profit.
    max_buy = resale - diesel - cleaning - fee - req
    return {
        "diesel": diesel, "cleaning": cleaning, "fee": fee, "profit": profit,
        "required_profit": req, "roi": roi, "max_buy": max_buy,
    }
