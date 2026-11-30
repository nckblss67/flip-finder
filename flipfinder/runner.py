"""The main loop: collect on schedule, evaluate, alert (or print in dry-run), handle commands."""
from __future__ import annotations

import logging
import time
from datetime import datetime, time as dtime, timezone
from zoneinfo import ZoneInfo

from .alerts import format_alert, strip_html
from .collectors import build_collectors
from .geo import Geo
from .pipeline import Pipeline, Reject, Retry
from .vetting import Vetter

log = logging.getLogger(__name__)


def parse_quiet_hours(s: str | None) -> tuple[dtime, dtime] | None:
    if not s:
        return None
    a, b = [x.strip() for x in s.split("-")]
    return dtime.fromisoformat(a), dtime.fromisoformat(b)


def in_quiet_hours(now_local: datetime, window: tuple[dtime, dtime] | None) -> bool:
    if not window:
        return False
    start, end = window
    t = now_local.time()
    if start <= end:
        return start <= t < end
    return t >= start or t < end  # crosses midnight


class Runner:
    def __init__(self, cfg, db, dry_run: bool = True, show_rejects: bool = False,
                 offline: bool = False, mock_ai: bool = False):
        self.cfg = cfg
        self.db = db
        self.dry_run = dry_run
        self.show_rejects = show_rejects
        self.tz = ZoneInfo(cfg.get("timezone", "Europe/London"))
        self.quiet = parse_quiet_hours(cfg.get("quiet_hours"))
        self.geo = Geo(cfg, db, offline=offline)
        self.collectors = build_collectors(cfg, db, self.geo) if not offline else []
        self.pipeline = Pipeline(cfg, db, self.geo, Vetter(cfg, db, mock=mock_ai),
                                 {c.name: c for c in self.collectors})
        self.telegram = None
        if not dry_run:
            from .telegram import Telegram
            self.telegram = Telegram()
        self.stats = {"seen": 0, "alerted": 0, "rejected": 0}

    # ---------- one listing ----------
    def handle(self, listing) -> None:
        if self.db.seen(listing.source, listing.id):
            return
        self.stats["seen"] += 1
        try:
            deal = self.pipeline.evaluate(listing)
        except Retry:
            return
        except Reject as r:
            self.stats["rejected"] += 1
            self.db.record_listing(listing, "rejected", str(r))
            if self.show_rejects:
                price = "?" if listing.price is None else f"£{listing.price:.0f}"
                print(f"  ✗ [{listing.source}] {listing.title[:60]} ({price}): {r}")
            return
        except Exception as e:
            log.exception("Error evaluating %s", listing.key)
            self.db.record_listing(listing, "error", str(e))
            return
        self.stats["alerted"] += 1
        self.db.record_listing(listing, "alerted", f"profit £{deal.profit:.0f}")
        self.alert(deal)

    def alert(self, deal) -> None:
        now = datetime.now(timezone.utc)
        quiet = in_quiet_hours(now.astimezone(self.tz), self.quiet)
        override = float(self.cfg.get("quiet_hours_override_profit", 80))
        hold = quiet and deal.profit < override
        status = "dry_run" if self.dry_run else ("held" if hold else "sent")
        deal.alert_id = self.db.add_alert(deal, status, "")
        text = format_alert(deal, self.cfg, now=now, html_mode=True)
        self.db.set_alert_text(deal.alert_id, text)

        if self.dry_run:
            print("\n" + "─" * 70)
            if hold:
                print("(quiet hours: this would be held until they end)")
            print(strip_html(format_alert(deal, self.cfg, now=now, html_mode=False)))
            print("─" * 70)
            return
        if hold:
            log.info("Holding alert #%s until quiet hours end", deal.alert_id)
            return
        self.telegram.send(text)

    def flush_held(self) -> None:
        if self.dry_run or in_quiet_hours(datetime.now(self.tz), self.quiet):
            return
        for a in self.db.held_alerts():
            found = datetime.fromisoformat(a["created_at"]).astimezone(self.tz).strftime("%H:%M")
            note = f"🌙 Found overnight at {found}: check it's still listed.\n"
            if self.telegram.send(note + a["text"]):
                self.db.set_alert_status(a["alert_id"], "sent")

    # ---------- commands ----------
    def command(self, text: str) -> str:
        from .telegram import HELP
        parts = text.split()
        cmd = parts[0].lower().split("@")[0]
        args = parts[1:]
        if cmd in ("/start", "/help"):
            return HELP
        if cmd == "/pause":
            self.db.kv_set("paused", True)
            return "Paused. No scanning or alerts until /resume."
        if cmd == "/resume":
            self.db.kv_set("paused", False)
            return "Resumed."
        if cmd == "/threshold":
            if not args:
                return f"Minimum profit is £{self.pipeline.min_profit():.0f}."
            try:
                v = float(args[0].replace("£", ""))
            except ValueError:
                return "Usage: /threshold 50"
            self.db.kv_set("min_profit", v)
            return f"Minimum profit set to £{v:.0f}."
        if cmd == "/check":
            from .quote import quote
            return quote(self.cfg, self.geo, self.pipeline.min_profit(), " ".join(args))
        if cmd == "/bought":
            if len(args) != 2:
                return "Usage: /bought <alert number> <price>, e.g. /bought 12 45"
            try:
                aid, price = int(args[0].lstrip("#")), float(args[1].replace("£", ""))
            except ValueError:
                return "Usage: /bought 12 45"
            if not self.db.mark_bought(aid, price):
                return f"No alert #{aid}."
            return f"Marked #{aid} as bought for £{price:.0f}."
        if cmd == "/status":
            paused = self.db.kv_get("paused", False)
            spend = self.db.month_spend()
            cap = self.cfg.section("budget").get("monthly_cap_gbp", 0)
            srcs = ", ".join(c.name for c in self.collectors) or "none"
            return (f"{'PAUSED' if paused else 'Running'} · sources: {srcs}\n"
                    f"Min profit £{self.pipeline.min_profit():.0f}\n"
                    f"Spend this month £{spend:.2f} of £{cap}")
        return "Unknown command. Send /help."

    # ---------- scheduled mode (GitHub Actions etc.) ----------
    def run_scheduled(self) -> None:
        """One pass, then exit: answer Telegram commands, send held alerts, scan every source once."""
        if self.telegram:
            self.telegram.process_pending(self.command, self.db)
            self.flush_held()
        if self.db.kv_get("paused", False):
            print("Paused (send /resume in Telegram).")
            return
        for c in self.collectors:
            if c.paid and self.pipeline.over_budget():
                self._budget_warning()
                continue
            try:
                listings = c.collect()
            except Exception as e:
                log.warning("%s collector failed: %s", c.name, e)
                print(f"{c.name}: FAILED: {e}")
                continue
            before = dict(self.stats)
            for listing in listings:
                self.handle(listing)
            print(f"{c.name}: {len(listings)} listings, {self.stats['seen'] - before['seen']} new, "
                  f"{self.stats['alerted'] - before['alerted']} alerted")

    # ---------- main loop ----------
    def run(self, once: bool = False) -> None:
        if not self.collectors:
            log.error("No sources enabled in config.yaml.")
            return
        if self.telegram:
            self.telegram.start_command_listener(self.command)
            self.telegram.send("Flip Finder started. Send /help for commands.", html=False)
        mode = "DRY RUN (printing alerts here, nothing sent)" if self.dry_run else "LIVE (alerts go to Telegram)"
        print(f"Flip Finder running: {mode}. Sources: {', '.join(c.name for c in self.collectors)}")
        last: dict[str, float] = {}
        while True:
            if self.db.kv_get("paused", False):
                time.sleep(30)
                continue
            if self.telegram:
                self.flush_held()
            for c in self.collectors:
                if not once and time.time() - last.get(c.name, 0) < c.interval_minutes * 60:
                    continue
                last[c.name] = time.time()
                if c.paid and self.pipeline.over_budget():
                    self._budget_warning()
                    continue
                try:
                    listings = c.collect()
                except Exception as e:
                    log.warning("%s collector failed: %s", c.name, e)  # other sources keep going
                    continue
                before = dict(self.stats)
                for listing in listings:
                    self.handle(listing)
                log.info("%s: %d listings, %d new, %d alerted", c.name, len(listings),
                         self.stats["seen"] - before["seen"], self.stats["alerted"] - before["alerted"])
            if once:
                print(f"\nDone. New listings: {self.stats['seen']}, alerts: {self.stats['alerted']}, "
                      f"rejected: {self.stats['rejected']}. Spend this month: £{self.db.month_spend():.2f}")
                return
            time.sleep(20)

    def _budget_warning(self) -> None:
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        if self.db.kv_get("budget_warned") == month:
            return
        self.db.kv_set("budget_warned", month)
        msg = (f"Monthly budget cap (£{self.cfg.section('budget').get('monthly_cap_gbp')}) reached. "
               "Paid sources and AI vetting are paused until next month. Raise budget.monthly_cap_gbp to continue.")
        log.warning(msg)
        if self.telegram:
            self.telegram.send(msg, html=False)
