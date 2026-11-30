"""Command line.

  python -m flipfinder run --dry-run            scan on schedule, print alerts here
  python -m flipfinder run --dry-run --once     one pass of every source, then stop
  python -m flipfinder run                      live: alerts go to Telegram
  python -m flipfinder replay FILE --offline    run saved listings through the filters and maths (no keys needed)
  python -m flipfinder check                    check config.yaml and .env
  python -m flipfinder recent                   last 50 listings and why they were kept or rejected
  python -m flipfinder telegram-chat-id         find your Telegram chat ID
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import sys
import tempfile
from pathlib import Path

from .config import ROOT, ConfigError, load_config, missing_keys, validate_for_run
from .db import DB


def setup_logging(verbose: bool) -> None:
    (ROOT / "logs").mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(ROOT / "logs" / "flipfinder.log", maxBytes=2_000_000,
                                              backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    ch = logging.StreamHandler()
    ch.setFormatter(fmt)
    ch.setLevel(logging.INFO if verbose else logging.WARNING)
    root.addHandler(ch)
    for noisy in ("httpx", "httpcore", "urllib3", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main(argv=None) -> int:
    # Windows terminals: make sure emoji and £ print.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    p = argparse.ArgumentParser(prog="flipfinder", description="Find washing machines and dryers worth flipping.")
    p.add_argument("--config", help="path to config.yaml (default: the one in the project folder)")
    p.add_argument("--db", help="path to the SQLite database (default: flipfinder.db)")
    p.add_argument("-v", "--verbose", action="store_true", help="show progress logs")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="scan the sites")
    r.add_argument("--dry-run", action="store_true", help="print alerts here instead of sending to Telegram")
    r.add_argument("--once", action="store_true", help="one pass then stop")
    r.add_argument("--show-rejects", action="store_true", help="also print every rejected listing and why")
    r.add_argument("--scheduled", action="store_true",
                   help="one pass for a scheduler (GitHub Actions): answer commands, scan once, exit quietly")

    rp = sub.add_parser("replay", help="run saved listings (JSON) through the filters and profit maths")
    rp.add_argument("file")
    rp.add_argument("--offline", action="store_true",
                    help="no network or keys: keyword stand-in for the AI, straight-line distances")

    sub.add_parser("check", help="check config and keys")
    sub.add_parser("recent", help="show the last 50 decisions")
    sub.add_parser("telegram-chat-id", help="print your Telegram chat ID")
    sub.add_parser("telegram-test", help="send a test message to your phone")
    q = sub.add_parser("quote", help='profit maths for one listing, e.g. quote "45 Durham, Bosch washing machine 8kg"')
    q.add_argument("text")

    a = p.parse_args(argv)
    setup_logging(a.verbose)
    try:
        cfg = load_config(a.config)
    except ConfigError as e:
        print(e)
        return 2

    if a.cmd == "telegram-chat-id":
        from .telegram import print_chat_ids
        print_chat_ids()
        return 0

    if a.cmd == "quote":
        from .geo import Geo
        from .quote import quote
        db = DB(a.db or ROOT / "flipfinder.db")
        print(quote(cfg, Geo(cfg, db), float(db.kv_get("min_profit", cfg.get("min_profit", 40))), a.text))
        return 0

    if a.cmd == "telegram-test":
        from .telegram import Telegram
        try:
            ok = Telegram().send("✅ Flip Finder is connected. Deal alerts will arrive here.", html=False)
        except RuntimeError as e:
            print(e)
            return 2
        print("Test message sent: check your phone." if ok else "Telegram refused the message (see log).")
        return 0 if ok else 1

    if a.cmd == "check":
        problems = validate_for_run(cfg)
        keys = missing_keys(cfg, dry_run=False)
        for x in problems:
            print("CONFIG:", x)
        for k in keys:
            print("MISSING in .env:", k)
        if not problems and not keys:
            print("Config and keys look complete.")
        return 1 if problems else 0

    if a.cmd == "recent":
        db = DB(a.db or ROOT / "flipfinder.db")
        for row in db.recent_decisions():
            price = "?" if row["price"] is None else f"£{row['price']:.0f}"
            print(f"{row['first_seen'][:16]} {row['source']:8} {row['decision']:9} {price:>5}  "
                  f"{(row['title'] or '')[:50]:50}  {row['reason']}")
        return 0

    from .runner import Runner

    if a.cmd == "replay":
        from .models import Listing
        problems = validate_for_run(cfg)
        if problems:
            print("Config not ready:\n  " + "\n  ".join(problems))
            return 2
        tmp = Path(tempfile.mkdtemp()) / "replay.db"  # fresh database so replays don't touch the real one
        db = DB(a.db or tmp)
        runner = Runner(cfg, db, dry_run=True, show_rejects=True, offline=a.offline, mock_ai=a.offline)
        with open(a.file, encoding="utf-8") as f:
            rows = json.load(f)
        print(f"Replaying {len(rows)} listings{' (offline: keyword AI stand-in, straight-line distance)' if a.offline else ''}\n")
        for row in rows:
            runner.handle(Listing.from_dict(row))
        print(f"\nAlerts: {runner.stats['alerted']}, rejected: {runner.stats['rejected']}")
        return 0

    if a.cmd == "run":
        problems = validate_for_run(cfg)
        keys = missing_keys(cfg, dry_run=a.dry_run)
        if problems or keys:
            print("Not ready to run:")
            for x in problems:
                print("  CONFIG:", x)
            for k in keys:
                print("  MISSING in .env:", k)
            return 2
        # Dry runs use their own database (and Facebook memory), so listings seen while
        # testing still alert when live.
        db = DB(a.db or ROOT / ("flipfinder-dryrun.db" if a.dry_run else "flipfinder.db"))
        if a.dry_run and cfg.source("facebook"):
            cfg["sources"]["facebook"]["cache_prefix"] = "flipfinder-fb-dryrun-"
        runner = Runner(cfg, db, dry_run=a.dry_run, show_rejects=a.show_rejects)
        if a.scheduled:
            runner.run_scheduled()
            return 0
        try:
            runner.run(once=a.once)
        except KeyboardInterrupt:
            print("\nStopped.")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
