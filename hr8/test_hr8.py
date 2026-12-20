#!/usr/bin/env python3
"""Offline checks for hr8_paper.py (no network)."""
import datetime as dt, math, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hr8_paper as x
n = 0
def check(name, cond):
    global n
    n += 1
    if not cond:
        print("FAIL", name); sys.exit(1)
U = dt.timezone.utc
check("phi 0", abs(x.phi(0) - 0.5) < 1e-12)
check("phi 1", abs(x.phi(1) - 0.841344746) < 1e-6)
check("phi sym", abs(x.phi(-0.7) + x.phi(0.7) - 1) < 1e-12)
check("sigma few", x.sigma_1m([1, 1.01, 1.0]) is None)
cl = [100 * math.exp(0.001 * ((-1) ** i)) for i in range(16)]
check("sigma value", abs(x.sigma_1m(cl) - 0.002) < 1e-4)
check("sigma flat none", x.sigma_1m([5.0] * 16) is None)
z, p = x.model_p(100.0, 100.0, 0.001)
check("model at the money", z == 0 and abs(p - 0.5) < 1e-12)
z, p = x.model_p(100.0, 100.3, 0.001)
check("model above", z > 1.0 and 0.84 < p < 0.88)          # ln(1.003)/(0.001*sqrt(7.5)) = 1.094
z2, p2 = x.model_p(100.0, 99.7, 0.001)
check("model below mirror", abs(p + p2 - 1) < 2e-3 and p2 < 0.2)
check("model bad input", x.model_p(None, 1, 0.001) == (None, None) and x.model_p(1, 1, 0) == (None, None))
check("book top", x.book_top({"orderbook_fp": {"yes_dollars": [["0.70", "5"], ["0.74", "12.5"]], "no_dollars": [["0.20", "3"], ["0.24", "8"]]}}) == (0.74, 12.5, 0.76, 8.0))
check("book empty", x.book_top({}) == (None, None, None, None))
check("base yes", x.base_pick(0.74, 0.76) == ("yes", 0.76))
check("base no", x.base_pick(0.24, 0.26) == ("no", 0.76))
check("base none mid", x.base_pick(0.50, 0.52) == ("", None))
check("base 0.80 excluded", x.base_pick(0.78, 0.80) == ("", None))
check("base wide spread", x.base_pick(0.70, 0.75) == ("", None))
check("base 3c spread ok", x.base_pick(0.70, 0.73) == ("yes", 0.73))
check("model pick yes", x.model_pick(0.60, 0.62, 0.72)[:2] == ("yes", 0.62))
check("model pick needs edge", x.model_pick(0.68, 0.70, 0.72) == ("", None, None))
check("model pick needs 70", x.model_pick(0.50, 0.52, 0.65) == ("", None, None))
check("model pick no side", x.model_pick(0.38, 0.40, 0.25)[:2] == ("no", 0.62))
check("model pick ask cap", x.model_pick(0.02, 0.03, 0.01) == ("", None, None))       # NO ask 0.98 > 0.95
check("model pick none p", x.model_pick(0.6, 0.62, None) == ("", None, None))
t = dt.datetime(2026, 12, 20, 19, 5, 0, tzinfo=U)
check("next close", x.next_close(t) == dt.datetime(2026, 12, 20, 19, 15, tzinfo=U))
check("next close late", x.next_close(dt.datetime(2026, 12, 20, 19, 6, 55, tzinfo=U)) == dt.datetime(2026, 12, 20, 19, 30, tzinfo=U))
check("next close exact", x.next_close(dt.datetime(2026, 12, 20, 19, 7, 0, tzinfo=U)) == dt.datetime(2026, 12, 20, 19, 30, tzinfo=U))
rows = [{"status": "OK", "base_side": "yes", "base_ask": "0.75", "result": "yes", "slot_close_utc": "2026-12-20T19:15:00Z"},
        {"status": "OK", "base_side": "no", "base_ask": "0.75", "result": "yes", "slot_close_utc": "2026-12-20T19:15:00Z"},
        {"status": "OK", "base_side": "", "base_ask": "", "result": "yes", "slot_close_utc": "2026-12-20T19:15:00Z"}]
s = x.line_stats(rows, "base_side", "base_ask")
fee = 0.07 * 0.75 * 0.25
check("stats", s["bets"] == 2 and s["wins"] == 1 and abs(s["net"] - ((0.25 - fee) + (-0.75 - fee))) < 1e-4)
check("fields", "cb_at_open" in x.OBS_F and "model_p" in x.OBS_F and len(x.COINS) == 9)
print("OK", n, "checks")
