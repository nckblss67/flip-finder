from datetime import datetime
from pathlib import Path

import pytest

from flipfinder.config import load_config
from flipfinder.db import DB
from flipfinder.filters import find_reject_phrase, guess_type, reject_reason_text
from flipfinder.models import Listing
from flipfinder.profit import diesel_cost, profit_breakdown, required_profit, resale_estimate
from flipfinder.runner import in_quiet_hours, parse_quiet_hours, Runner

HERE = Path(__file__).parent
CFG = HERE / "fixtures" / "config.replay.yaml"


@pytest.fixture
def cfg():
    return load_config(CFG)


# ---------- diesel and profit maths (the brief's formulas) ----------

def test_diesel_formula():
    # 14.6 mi round trip, 28 mpg, £1.45/l: 14.6 / 28 * 4.546 * 1.45
    assert diesel_cost(14.6, 28, 1.45) == pytest.approx(3.437, abs=0.001)


def test_required_profit_grows_beyond_10_miles():
    assert required_profit(40, 5, 1.0) == 40
    assert required_profit(40, 10, 1.0) == 40
    assert required_profit(40, 20, 1.0) == 50  # brief's example


def test_profit_breakdown(cfg):
    bd = profit_breakdown(cfg, resale=115, buy_price=45, round_trip_miles=14.6, one_way_miles=7.3, min_profit=40)
    assert bd["diesel"] == pytest.approx(3.437, abs=0.001)
    assert bd["profit"] == pytest.approx(115 - 45 - 3.437 - 8, abs=0.01)
    assert bd["roi"] == pytest.approx(bd["profit"] / (45 + bd["diesel"]))
    assert bd["max_buy"] == pytest.approx(115 - 3.437 - 8 - 40, abs=0.01)


def test_resale_adjustments(cfg):
    assert resale_estimate(cfg, "washing_machine", "premium", None, None) == 140
    assert resale_estimate(cfg, "washing_machine", "premium", 10, None) == 115   # 140 * 0.85 = 119 -> 115
    assert resale_estimate(cfg, "washing_machine", "premium", None, 9) == 150    # 140 * 1.1 = 154 -> 150


def test_brand_tiers(cfg):
    assert cfg.tier_for_brand("Bosch") == "premium"
    assert cfg.tier_for_brand("hotpoint") == "mid"
    assert cfg.tier_for_brand("Logik") == "budget"
    assert cfg.tier_for_brand("") == "budget"


# ---------- text filters ----------

@pytest.mark.parametrize("text,hit", [
    ("Spares or repair", True),
    ("Leaking from the bottom", True),
    ("No leaks, works fine", False),
    ("Fault free, great machine", False),
    ("Has a fault with the door", True),
    ("Showing E18 code", True),
    ("Error code F21", True),
    ("Collection from NE12 please", False),
    ("Won't spin", True),
    ("Untested, came with house", True),
    ("It occasionally displays a door-not-closed error", True),
    ("No errors, works perfectly", False),
    ("Only used occasionally, works perfectly", False),
])
def test_reject_phrases(cfg, text, hit):
    assert (find_reject_phrase(text, cfg["reject_phrases"]) is not None) == hit


def _l(title, desc="", **kw):
    return Listing(source="t", id=title, url="", title=title, description=desc, price=kw.pop("price", 30), **kw)


def test_non_appliance_and_integrated(cfg):
    assert "not an appliance" in reject_reason_text(_l("Washing machine pedestal"), cfg)
    assert "integrated" in reject_reason_text(_l("Bosch integrated washing machine", "works"), cfg)
    assert reject_reason_text(_l("Bosch washing machine", "fully working"), cfg) is None


def test_sold_as_seen(cfg):
    assert "sold as seen" in reject_reason_text(_l("Hotpoint washer", "Sold as seen"), cfg)
    assert reject_reason_text(_l("Hotpoint washer", "Sold as seen, fully working"), cfg) is None


def test_trade_seller(cfg):
    assert "trade" in reject_reason_text(_l("Bosch washer", "Reconditioned, 3 months warranty"), cfg)


def test_guess_type():
    assert guess_type("LG Washer Dryer 9kg") == "washer_dryer"
    assert guess_type("Beko condenser dryer") == "tumble_dryer"
    assert guess_type("Bosch washing machine") == "washing_machine"


# ---------- quiet hours ----------

def test_quiet_hours_cross_midnight():
    w = parse_quiet_hours("23:00-07:00")
    assert in_quiet_hours(datetime(2026, 1, 1, 23, 30), w)
    assert in_quiet_hours(datetime(2026, 1, 1, 6, 59), w)
    assert not in_quiet_hours(datetime(2026, 1, 1, 7, 0), w)
    assert not in_quiet_hours(datetime(2026, 1, 1, 12, 0), w)


# ---------- whole pipeline on the sample listings (offline) ----------

def test_replay_fixture(cfg, tmp_path):
    import json
    db = DB(tmp_path / "t.db")
    runner = Runner(cfg, db, dry_run=True, offline=True, mock_ai=True)
    rows = json.loads((HERE / "fixtures" / "sample_listings.json").read_text(encoding="utf-8"))
    for row in rows:
        runner.handle(Listing.from_dict(row))
    decisions = {r["id"]: (r["decision"], r["reason"]) for r in db.recent_decisions(100)}
    alerted = {k for k, (d, _) in decisions.items() if d == "alerted"}
    assert alerted == {"g1", "g4", "e5", "g9", "e10"}, decisions
    assert "spares" in decisions["g3"][1]
    assert "min drive" in decisions["g6"][1]
    assert "pedestal" in decisions["g7"][1]
    assert "integrated" in decisions["g8"][1]
    assert "error" in decisions["g11"][1].lower()
    assert "over max" in decisions["g12"][1]
    assert "profit" in decisions["g2"][1]
