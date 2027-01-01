#!/usr/bin/env python3
"""Offline checks for lr1_paper.py (no network)."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lr1_paper as L

N = 0


def ok(c, msg):
    global N
    N += 1
    if not c:
        raise SystemExit("FAIL: " + msg)


def near(a, b, e=1e-6):
    return abs(a - b) < e


# --- reward formula: target 1000, one fifth = 200, each tick under the reference halves
lv = [(0.50, 100.0), (0.49, 150.0), (0.48, 400.0), (0.47, 500.0)]
ok(near(L.share(lv, 0.49, 50, 1000, .5), 50 / (100 + 200 + 200 + 125)), "share at the reference, level included whole")
ok(near(L.share(lv, 0.47, 100, 1000, .5), 25 / (100 + 150 + 200 + 150)), "share two ticks under the reference")
ok(L.share(lv, 0.46, 50, 1000, .5) == 0.0, "an order below the qualifying levels earns nothing")
ok(L.share([(0.5, 300.0)], 0.49, 50, 1000, .5) is None, "side misses the target size")
ok(near(L.share([(0.5, 960.0)], 0.49, 50, 1000, .5), 25 / 985), "our size helps to reach the target")
bk = {"yes": lv, "no": [(0.45, 2000.0)]}
ok(near(L.snapshot(bk, {"yes": (0.49, 50)}, 1000, .5), 50 / 625 / 2), "one side only: half weight")
ok(L.snapshot({"yes": lv, "no": [(0.45, 10.0)]}, {"yes": (0.49, 50)}, 1000, .5) == 0.0, "other side short: snapshot does not count")
# --- quotes and fills
ok(L.quote(bk, "A", "yes") == (0.49, 51) and L.quote(bk, "B", "yes") == (0.5, 50), "quotes")
ok(L.quote({"yes": [(0.04, 9.0)], "no": []}, "B", "yes") is None and L.quote({"yes": [], "no": []}, "A", "no") is None, "no quote")
tape = [("yes", 0.49, 20.0), ("no", 0.30, 99.0), ("yes", 0.50, 500.0)]
ok(L.filled(tape, "yes", 0.49, 51, "touch") == 20.0 and L.filled(tape, "yes", 0.49, 51, "through") == 0.0, "touch and through")
ok(L.filled(tape + [("yes", 0.48, 1.0)], "yes", 0.49, 51, "through") == 51.0, "through fills in full")
v, sold = L.sell_value([(0.5, 10.0), (0.4, 10.0)], 15, 1)
ok(near(v, 5 - .18 + 2 - .09) and sold == 15, "selling walks the book and pays the fee")
ok(near(L.mid(bk, "yes"), 0.525), "mid")


# --- a whole story with a mocked exchange
class X:
    def __init__(s):
        s.book = {"yes": [(0.50, 100.0), (0.49, 1500.0)], "no": [(0.45, 100.0), (0.44, 1500.0)]}
        s.tape, s.status, s.result, s.fail, s.end = [], "active", "", False, 30 * 86400

    def get(s, path, **q):
        if s.fail:
            raise RuntimeError("down")
        if path == "/incentive_programs":
            return {"incentive_programs": [{"incentive_type": "liquidity", "series_ticker": "S", "market_ticker": "E-1", "start_date": L.iso(T0 - 3600),
                    "end_date": L.iso(T0 + 7 * 86400 - 3600), "period_reward": 980000, "target_size_fp": "1000", "discount_factor_bps": 5000}]}
        if path == "/series":
            return {"series": [{"ticker": "S", "category": "Economics", "fee_type": "quadratic", "fee_multiplier": 1}]}
        if path == "/markets":
            return {"markets": [{"ticker": "E-1", "event_ticker": "E", "status": s.status, "result": s.result, "price_level_structure": "linear_cent",
                    "close_time": L.iso(T0 + s.end), "yes_bid_dollars": str(s.book["yes"][0][0]), "no_bid_dollars": str(s.book["no"][0][0])}]}
        if path == "/markets/orderbooks":
            return {"orderbooks": [{"ticker": "E-1", "orderbook_fp": {k + "_dollars": [[str(p), str(n)] for p, n in v] for k, v in s.book.items()}}]}
        if path == "/markets/trades":
            return {"trades": [{"created_time": L.iso(t), "taker_outcome_side": "no" if side == "yes" else "yes", side + "_price_dollars": str(p),
                                "count_fp": str(n)} for t, side, p, n in s.tape if q["min_ts"] <= t <= q["max_ts"]]}


def story():
    d = tempfile.mkdtemp()
    return L.Run(L.load(d), d), X()


T0 = L.dt.datetime(2027, 1, 3, 15, 0, tzinfo=L.dt.timezone.utc).timestamp()
r, x = story(); L.get = x.get
ok(r.step(T0), "first poll"); b = r.st["books"]["A-touch"]; m = b["mk"]["E-1"]
ok(r.st["counting"] and m["orders"] == {"yes": (0.49, 51), "no": (0.44, 56)}, "orders placed 1c behind")
r.step(T0 + 300)
s = L.snapshot(x.book, m["orders"], 1000, .5)
ok(near(b["reward"], 14 * 300 / 86400 * s) and b["cash"] == 0, "reward of one quiet interval")
x.tape = [(T0 + 400, "yes", 0.49, 30.0)]; rw = b["reward"]
r.step(T0 + 600)
ok(b["mk"]["E-1"]["pos"]["yes"] == 30 and near(b["cash"], -14.7) and "yes" not in b["mk"]["E-1"]["orders"], "touch fill, that side goes quiet")
ok(r.st["books"]["A-through"]["mk"]["E-1"]["pos"]["yes"] == 0 and r.st["books"]["B-through"]["mk"]["E-1"]["pos"]["yes"] == 50, "through model")
ok(0 < b["reward"] - rw < 14 * 300 / 86400 * s, "the filled side earns nothing in that interval")
ok(near(b["last_eq"], -14.7 + 15 - .53), "marked at what the bids pay, after the fee")
x.tape = [(T0 + 700, "no", 0.44, 30.0)]
r.step(T0 + 900)
ok(b["mk"]["E-1"]["pos"] == {"yes": 0.0, "no": 0.0} and near(b["cash"], 30 * .07), "a pair locks in 7 cents")
x.tape = [(T0 + 1000, "yes", 0.49, 51.0)]; r.step(T0 + 1200)
x.book = {"yes": [(0.42, 2000.0)], "no": [(0.55, 2000.0)]}; r.step(T0 + 1500)
ok("E-1" not in b["mk"] and "E-1" in b["banned"] and near(b["cash"], 2.1 - 51 * .07 - .87), "5 cent move: sold and never used again")
c = b["cash"]; r.step(T0 + 6000); ok("E-1" not in b["mk"] and b["cash"] == c, "banned stays out after a re-rank")
# failed reading: nothing changes, later the tape is read for the whole gap
r, x = story(); L.get = x.get; r.step(T0); x.fail = True
st0 = L.json.dumps(r.st)
try:
    r.step(T0 + 300); ok(False, "a dead exchange must raise")
except RuntimeError:
    pass
r.st = L.json.loads(st0); x.fail = False; x.tape = [(T0 + 200, "yes", 0.48, 5.0)]; r.step(T0 + 3000)
b = r.st["books"]["A-through"]
ok(b["mk"]["E-1"]["pos"]["yes"] == 51, "fill during a gap is found")
ok(b["reward"] <= 14 * 600 / 86400 * .5, "a long gap earns at most 10 minutes of reward")
# settlement
x.status, x.result = "finalized", "no"; r.step(T0 + 3300)
ok("E-1" not in b["mk"] and near(b["cash"], -51 * .49), "lost at settlement")
ok(b["any_stop"] and b["day_stop"], "-$20 day stop")
# day change
r.step(T0 + 86400)
ok(not b["day_stop"] and b["any_stop"] and os.path.exists(os.path.join(r.dir, "daily.csv")), "new day")
ok(r.save()["verdict"] == "FAIL", "a stop in arm A is a FAIL")
# warm-up is thrown away at the start of counting
T1 = L.dt.datetime(2027, 1, 2, 4, 58, tzinfo=L.dt.timezone.utc).timestamp()
r, x = story(); L.get = x.get; T0 = T1; r.step(T1); r.st["books"]["A-touch"]["cash"] = -5.0; r.step(T1 + 300)
ok(r.st["counting"] and r.st["books"]["A-touch"]["cash"] == 0 and r.st["books"]["A-touch"]["mk"], "starts flat on Jan 2 ET")
# leaves 24 hours before the end
r, x = story(); L.get = x.get; T0 = T1 + 864000; x.end = 49 * 3600; r.step(T0); ok(r.st["books"]["A-touch"]["mk"], "enters with 49 hours left")
r.step(T0 + 25.5 * 3600); ok(not r.st["books"]["A-touch"]["mk"], "leaves with less than 24 hours left")
# swept and settled inside one interval: the fill must count
r, x = story(); L.get = x.get; r.step(T0); b = r.st["books"]["A-through"]
x.tape, x.status, x.result = [(T0 + 100, "yes", 0.30, 500.0)], "finalized", "no"; r.step(T0 + 300)
ok(near(b["cash"], -51 * .49) and not b["mk"], "swept then settled")
# a book that crosses our order without a print fills it
r, x = story(); L.get = x.get; r.step(T0); b = r.st["books"]["A-through"]
x.book = {"yes": [(0.47, 1500.0)], "no": [(0.52, 1500.0)]}; r.step(T0 + 300)
ok(b["mk"]["E-1"]["pos"]["yes"] == 51, "crossed book fills")
print(f"lr1 offline checks: {N} passed")
