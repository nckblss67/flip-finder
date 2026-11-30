"""Vetting: what is it, and does it work?

Two ways, chosen by `ai.enabled` in config.yaml:
  * false (default, FREE): rules read the title/description. Fault words are already
    rejected earlier; here we decide type, brand, size, age and whether the seller says it works.
  * true (costs a little): Claude reads the text and the first photos.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime

from .config import env
from .filters import guess_brand, guess_type, has_working_claim
from .models import Listing, Vetting

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- free rules

WORKING = re.compile(
    r"\b(works?|working|worked)\b(?!\s+(?:out|from|surface|top))|"
    r"\b(fully functional|no (?:faults?|issues|problems)|fully tested|tested and working|perfect order|"
    r"in use (?:until|till|up to)|used (?:until|till|up to|right up)|still in use)\b",
    re.I,
)
AGE_YEARS = re.compile(r"\b(\d{1,2})\s*(?:years?|yrs?)\s*old\b", re.I)
BOUGHT_YEAR = re.compile(r"\b(?:bought|purchased|new)\s+(?:in\s+|back in\s+)?(20[0-2]\d)\b", re.I)
CAPACITY = re.compile(r"\b(\d{1,2}(?:\.\d)?)\s?kg\b", re.I)
NOT_MACHINE = re.compile(r"\b(wanted|wtb|looking for|we buy|cash for)\b", re.I)


def rule_vet(listing: Listing, cfg) -> Vetting:
    text = listing.text
    # Type comes from the title. The description is only trusted when the title is vague but
    # sounds like a machine (a brand, a "kg", or just a word or two): otherwise a rug or a sofa
    # that "can go in the washing machine" would count as a washing machine.
    t_type = guess_type(listing.title)
    if not t_type:
        title_words = listing.title.split()
        vague_machine_title = (len(title_words) <= 2 or CAPACITY.search(listing.title)
                               or guess_brand(listing.title, cfg.known_brands()))
        if vague_machine_title:
            t_type = guess_type(listing.description)
    if NOT_MACHINE.search(listing.title):
        t_type = None
    brand = listing.extra.get("brand") or guess_brand(text, cfg.known_brands()) or ""
    cap = CAPACITY.search(text)
    age = None
    m = AGE_YEARS.search(text)
    if m:
        age = float(m.group(1))
    else:
        m = BOUGHT_YEAR.search(text)
        if m:
            age = float(max(0, datetime.now().year - int(m.group(1))))
    claim = has_working_claim(text)
    if not claim:
        m = WORKING.search(text)
        claim = m.group(0) if m else ""
    condition = "working" if claim else "unknown"
    quote = ""
    if claim:
        # Short quote around the claim for the alert.
        i = text.lower().find(claim.lower())
        seg = text[max(0, i - 25): i + len(claim) + 25].replace("\n", " ").strip()
        quote = ("…" if i > 25 else "") + seg + "…"
    flags = []
    if age is not None and age >= float(cfg.section("resale_adjustments").get("old_age_years", 8)):
        flags.append(f"about {age:.0f} years old")
    return Vetting(
        type=t_type or "not_appliance",
        brand=brand,
        model="",
        capacity_kg=float(cap.group(1)) if cap and 3 <= float(cap.group(1)) <= 15 else None,
        approx_age_years=age,
        freestanding=True,  # integrated machines are already rejected by the text filter
        condition=condition,
        red_flags=flags,
        confidence=0.7 if claim else 0.5,
        working_quote=quote,
    )


# Kept for the offline tests.
mock_vet = rule_vet

# ---------------------------------------------------------------- Claude (optional)

SYSTEM = """You check second-hand UK listings for someone who buys working washing machines and tumble dryers, \
cleans them and resells them locally. Read the listing text and photos and report what the item is and whether it \
is likely to be working. Be conservative: if the seller does not say it works, condition is "unknown", not \
"likely_working". Use "working" only when the seller clearly says it works. Use "faulty" for any described fault, \
error code, leak, noise, spin/drain/heat problem, damage, missing parts, or "spares or repair". \
type is "not_appliance" for parts, pedestals, stacking or vent kits, wanted ads, or anything that is not a whole \
washing machine, tumble dryer or washer dryer. \
red_flags: short phrases for genuine concerns about condition or the deal (e.g. "rust on drum", \
"photos show water on floor", "very old model"). Leave it empty when there are none. \
approx_age_years: estimate from the model number, design or text if you can, else null. \
working_quote: a short exact quote (under 12 words) from the ad that supports it working, or "" if none."""

SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["washing_machine", "tumble_dryer", "washer_dryer", "not_appliance"]},
        "brand": {"type": "string"},
        "model": {"type": "string"},
        "capacity_kg": {"type": ["number", "null"]},
        "approx_age_years": {"type": ["number", "null"]},
        "freestanding": {"type": "boolean"},
        "condition": {"type": "string", "enum": ["working", "likely_working", "unknown", "faulty"]},
        "red_flags": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "working_quote": {"type": "string"},
    },
    "required": ["type", "brand", "model", "capacity_kg", "approx_age_years", "freestanding",
                 "condition", "red_flags", "confidence", "working_quote"],
    "additionalProperties": False,
}


class Vetter:
    def __init__(self, cfg, db, mock: bool = False):
        self.cfg = cfg
        self.db = db
        self.ai = cfg.section("ai")
        self.use_ai = bool(self.ai.get("enabled", False)) and not mock
        self._client = None

    @property
    def paid(self) -> bool:
        return self.use_ai

    def _get_client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def vet(self, listing: Listing) -> Vetting:
        if not self.use_ai:
            return rule_vet(listing, self.cfg)
        n_photos = int(self.ai.get("photos", 2))
        try:
            return self._call(listing, listing.photos[:n_photos])
        except Exception as e:
            if listing.photos and _is_image_error(e):
                log.info("Image fetch failed for %s, retrying text-only", listing.key)
                return self._call(listing, [])
            raise

    def _call(self, listing: Listing, photos: list[str]) -> Vetting:
        content: list[dict] = [{"type": "image", "source": {"type": "url", "url": u}} for u in photos]
        price = "free" if listing.price == 0 else f"£{listing.price:.0f}" if listing.price is not None else "unknown"
        content.append({
            "type": "text",
            "text": f"Source: {listing.source}\nTitle: {listing.title}\nPrice: {price}\n"
                    f"Site condition field: {listing.site_condition or 'n/a'}\n\nDescription:\n"
                    f"{(listing.description or '(none)')[:3000]}",
        })
        resp = self._get_client().messages.create(
            model=self.ai.get("model", "claude-haiku-5-5"),
            max_tokens=4000,
            system=SYSTEM,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        )
        self._track_cost(resp)
        if resp.stop_reason == "refusal":
            raise RuntimeError("AI declined to vet this listing")
        text = next((b.text for b in resp.content if b.type == "text"), "")
        data = json.loads(text)
        v = Vetting(**{k: data.get(k) for k in Vetting.__dataclass_fields__ if k in data})
        v.red_flags = v.red_flags or []
        return v

    def _track_cost(self, resp) -> None:
        u = resp.usage
        usd = (u.input_tokens * float(self.ai.get("input_usd_per_million", 0.10))
               + u.output_tokens * float(self.ai.get("output_usd_per_million", 0.50))) / 1_000_000
        self.db.add_spend("claude_vetting", usd * float(self.cfg.section("budget").get("usd_to_gbp", 0.79)))


def _is_image_error(e: Exception) -> bool:
    msg = str(e).lower()
    return "image" in msg or "url" in msg
