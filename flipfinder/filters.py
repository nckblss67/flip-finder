"""Cheap text checks that run before any paid call."""
from __future__ import annotations

import re

NEGATIONS = {"no", "never", "without", "zero", "nil", "isn't", "not", "hasn't", "doesnt", "doesn't", "free"}
# Phrases where a negation in front flips the meaning ("no leaks", "never faulted", "fault free").
NEGATABLE = {"leak", "leaks", "leaking", "fault", "faults", "faulty", "error code", "bearing", "bearings",
             "drum noise", "noisy drum", "broken", "cracked", "smashed", "missing parts", "error", "errors"}
E_CODE = re.compile(r"\b(?:error|err)\s*(?:code\s*)?[ef]\s?-?\d{1,2}\b|\b[ef]\s?-\s?\d{1,2}\b|\b[ef]\d{2}\b", re.I)

WORKING_CLAIMS = re.compile(
    r"\b(fully working|full working order|working order|works (?:perfectly|fine|great|well)|"
    r"in working|perfect working|working perfectly|works a treat|good working|all working|"
    r"working fine|working well|still works|still working)\b",
    re.I,
)


def _norm(s: str) -> str:
    s = s.lower().replace("’", "'")
    return re.sub(r"\s+", " ", s)


def _phrase_hits(text: str, phrase: str) -> list[int]:
    p = re.escape(_norm(phrase)).replace(r"\ ", r"\s+")
    return [m.start() for m in re.finditer(rf"(?<![a-z]){p}(?![a-z])", text)]


def _negated(text: str, pos: int, phrase: str) -> bool:
    if phrase not in NEGATABLE:
        return False
    before = text[max(0, pos - 25):pos].split()[-3:]
    after = text[pos + len(phrase): pos + len(phrase) + 12]
    if any(w.strip(".,!") in NEGATIONS for w in before):
        return True
    return bool(re.match(r"\s*-?\s*free\b", after))  # "fault free", "leak-free"


def find_reject_phrase(text: str, phrases: list[str]) -> str | None:
    t = _norm(text)
    for phrase in sorted(phrases, key=len, reverse=True):
        for pos in _phrase_hits(t, phrase):
            if not _negated(t, pos, _norm(phrase)):
                return phrase
    if E_CODE.search(t):
        return "error/E-code"
    return None


def reject_reason_text(listing, cfg, include_description: bool = True) -> str | None:
    """Return a reason to reject based on text alone, or None to keep."""
    title = listing.title or ""
    t_title = _norm(title)

    for p in cfg.get("non_appliance_phrases") or []:
        if _phrase_hits(t_title, p):
            return f"not an appliance ('{p}' in title)"

    if listing.site_condition and "parts" in listing.site_condition.lower():
        return f"listed as '{listing.site_condition}'"

    text = listing.text if include_description else title
    hit = find_reject_phrase(text, cfg.get("reject_phrases") or [])
    if hit:
        return f"fault words: '{hit}'"

    t = _norm(text)
    if "sold as seen" in t and not WORKING_CLAIMS.search(t):
        return "'sold as seen' with no working claim"

    if not cfg.get("allow_integrated") and re.search(r"\b(integrated|built[- ]in)\b", t):
        if not re.search(r"\bnot integrated\b|\bfree ?standing\b", t):
            return "integrated machine"

    if cfg.get("exclude_trade_sellers", True):
        if listing.seller_type == "trade":
            return "trade seller"
        for p in cfg.get("trade_phrases") or []:
            if _phrase_hits(t, p):
                return f"looks like a trade seller ('{p}')"
    return None


def guess_type(title: str) -> str | None:
    """Rough type from the title, used for the best-case check before the AI runs."""
    t = _norm(title)
    if re.search(r"washer[\s-]?dryer|washer and dryer|wash ?& ?dry", t):
        return "washer_dryer"
    if re.search(r"dryer|drier", t):
        return "tumble_dryer"
    if re.search(r"washing machine|washer|\bwm\b", t):
        return "washing_machine"
    return None


def guess_brand(text: str, brands: list[str]) -> str | None:
    t = _norm(text)
    for b in brands:
        if re.search(rf"(?<![a-z]){re.escape(b.lower())}(?![a-z])", t):
            return b
    return None


def has_working_claim(text: str) -> str | None:
    m = WORKING_CLAIMS.search(text or "")
    return m.group(0) if m else None
