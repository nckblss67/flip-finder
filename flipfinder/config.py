"""Loads config.yaml and secrets from .env."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
APPLIANCE_TYPES = ("washing_machine", "tumble_dryer", "washer_dryer")
TIERS = ("premium", "mid", "budget")


class ConfigError(Exception):
    pass


class Config(dict):
    """config.yaml as a dict, plus helpers. Access like cfg["min_profit"]."""

    def section(self, name: str) -> dict:
        return self.get(name) or {}

    def source(self, name: str) -> dict:
        return (self.get("sources") or {}).get(name) or {}

    def tier_for_brand(self, brand: str | None) -> str:
        if not brand:
            return "budget"
        b = brand.strip().lower()
        for tier, brands in (self.get("brand_tiers") or {}).items():
            if any(b == x.lower() or b.startswith(x.lower() + " ") for x in brands):
                return tier
        return "budget"

    def known_brands(self) -> list[str]:
        out: list[str] = []
        for brands in (self.get("brand_tiers") or {}).values():
            out.extend(brands)
        return out


def load_config(path: str | os.PathLike | None = None) -> Config:
    load_dotenv(ROOT / ".env")
    p = Path(path) if path else ROOT / "config.yaml"
    if not p.exists():
        raise ConfigError(f"Config file not found: {p}")
    with open(p, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    base = data.pop("base", None)
    if base:  # a small override file on top of another config (used by the tests)
        merged = dict(load_config(p.parent / base))
        merged.update(data)
        data = merged
    if os.environ.get("HOME_POSTCODE", "").strip():  # kept out of config.yaml so the code can be public
        data["home_postcode"] = os.environ["HOME_POSTCODE"].strip()
    return Config(data)


def env(name: str) -> str | None:
    v = os.environ.get(name, "").strip()
    return v or None


def validate_for_run(cfg: Config) -> list[str]:
    """Problems that would make the profit maths meaningless. Empty list = OK."""
    problems = []
    if not cfg.get("home_postcode"):
        problems.append("No home postcode: add HOME_POSTCODE=... to .env.")
    if not cfg.get("vehicle_mpg"):
        problems.append("vehicle_mpg is 0 in config.yaml: fill in the pickup's real-world mpg.")
    if not cfg.get("diesel_price_per_litre"):
        problems.append("diesel_price_per_litre is 0 in config.yaml: fill in the current price, e.g. 1.45.")
    seeds = cfg.get("seed_resale_prices") or {}
    missing = [
        f"{t}.{tier}"
        for t in APPLIANCE_TYPES
        for tier in TIERS
        if not (seeds.get(t) or {}).get(tier)
    ]
    if missing:
        problems.append("seed_resale_prices still 0 for: " + ", ".join(missing))
    return problems


def missing_keys(cfg: Config, dry_run: bool) -> list[str]:
    needed = ["ORS_API_KEY"]
    if cfg.section("ai").get("enabled"):
        needed.append("ANTHROPIC_API_KEY")
    if cfg.source("ebay").get("enabled"):
        needed += ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"]
    if cfg.source("facebook").get("enabled"):
        needed.append("APIFY_TOKEN")
    if not dry_run:
        needed += ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]
    return [k for k in needed if not env(k)]


def get(cfg: Any, *keys, default=None):
    cur = cfg
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur
