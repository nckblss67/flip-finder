"""Collectors: each one returns a list of Listing objects."""
from __future__ import annotations

import logging

from .base import Collector
from .ebay import EbayCollector
from .facebook import FacebookCollector
from .gumtree import GumtreeCollector

log = logging.getLogger(__name__)

# Preloved and Freegle can be added here later.
REGISTRY: dict[str, type[Collector]] = {
    "ebay": EbayCollector,
    "gumtree": GumtreeCollector,
    "facebook": FacebookCollector,
}


def build_collectors(cfg, db, geo=None) -> list[Collector]:
    out = []
    for name, settings in (cfg.get("sources") or {}).items():
        if not (settings or {}).get("enabled"):
            continue
        cls = REGISTRY.get(name)
        if cls is None:
            log.warning("Source '%s' is enabled in config.yaml but not built yet. Skipping.", name)
            continue
        out.append(cls(cfg, db, geo) if cls is FacebookCollector else cls(cfg, db))
    return out
