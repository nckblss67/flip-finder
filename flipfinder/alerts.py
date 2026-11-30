"""Turn a Deal into the alert text (Telegram HTML, or plain text for the terminal)."""
from __future__ import annotations

import html
import re
from datetime import datetime, timezone

TYPE_NAMES = {"washing_machine": "washing machine", "tumble_dryer": "tumble dryer", "washer_dryer": "washer dryer"}


def _ago(dt: datetime | None, now: datetime) -> str:
    if not dt:
        return "just found"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    mins = max(0, int((now - dt).total_seconds() // 60))
    if mins < 60:
        return f"posted {mins} min ago"
    if mins < 48 * 60:
        return f"posted {mins // 60} h ago"
    return f"posted {mins // 1440} days ago"


def _money(x: float) -> str:
    return f"£{x:.2f}" if abs(x - round(x)) > 0.004 and abs(x) < 20 else f"£{x:.0f}"


def format_alert(deal, cfg, now: datetime | None = None, html_mode: bool = True, note: str = "") -> str:
    now = now or datetime.now(timezone.utc)
    esc = html.escape if html_mode else (lambda s: s)
    L, V, T = deal.listing, deal.vetting, deal.trip

    name_bits = [V.brand, V.model, TYPE_NAMES.get(V.type, V.type)]
    if V.capacity_kg:
        name_bits.append(f"{V.capacity_kg:g}kg")
    name = " ".join(b for b in name_bits if b) or L.title
    icon = "🟢" if deal.profit >= deal.required_profit + 20 else "🟡"
    unknown = V.condition == "unknown"

    lines = []
    head = f"{icon} {_money(deal.profit)} profit after diesel · {name}"
    if deal.alert_id:
        head += f"  #{deal.alert_id}"
    lines.append(esc(head))

    if L.is_auction:
        buy = (f"Auction, current bid {_money(L.price or 0)} → bid up to {_money(deal.max_bid or 0)}"
               f" → sell ~{_money(deal.resale)}")
    else:
        buy = f"Buy {'FREE' if not L.price else _money(L.price)} → sell ~{_money(deal.resale)}"
    trip = f"{T.round_trip_miles:.1f} mi round trip, {T.one_way_minutes:.0f} min each way"
    if T.estimated:
        trip += ", ESTIMATED: routing failed"
    lines.append(esc(f"💷 {buy} · diesel {_money(deal.diesel)} ({trip}) · cleaning {_money(deal.cleaning)}"
                     + (f" · fee {_money(deal.fee)}" if deal.fee else "")))
    roi = "∞" if deal.roi == float("inf") else f"{deal.roi * 100:.0f}%"
    lines.append(esc(f"📈 Needs {_money(deal.required_profit)} at this distance · return on spend {roi}"))

    when = _ago(L.posted_at, now)
    if L.is_auction and L.auction_ends_at:
        mins = int((L.auction_ends_at - now).total_seconds() // 60)
        when = f"auction ends in {mins // 60}h {mins % 60}m" if mins >= 0 else "auction ended"
    lines.append(esc(f"📍 {T.place or L.location} · {when} · {L.source}"))

    if unknown:
        lines.append(esc("❓ Condition unknown: ask if it works before going"))
    elif V.working_quote:
        lines.append(esc(f"✅ \"{V.working_quote}\""))
    else:
        lines.append(esc(f"✅ AI says {V.condition.replace('_', ' ')}"))
    lines.append(esc("⚠️ " + "; ".join(V.red_flags)) if V.red_flags else esc("⚠️ No red flags"))
    if note:
        lines.append(esc(note))

    if html_mode:
        lines.append(f'🔗 <a href="{html.escape(L.url, quote=True)}">{html.escape(L.title[:80])}</a>')
    else:
        lines.append(f"🔗 {L.url}")

    msgs = cfg.section("messages")
    if L.is_auction:
        msg = msgs.get("auction", "")
    elif unknown:
        msg = msgs.get("unknown_condition", "")
    else:
        msg = msgs.get("working", "")
    if msg:
        if html_mode and not L.is_auction:
            lines.append(f"💬 Tap to copy: <code>{html.escape(msg)}</code>")
        else:
            lines.append(esc(f"💬 {msg}"))
    return "\n".join(lines)


def strip_html(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s))
