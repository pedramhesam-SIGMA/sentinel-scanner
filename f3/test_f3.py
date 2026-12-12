"""Offline tests for the F3 paper logger. No network: the Kalshi API is mocked."""
import datetime as dt, json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import f3_paper as p

D = p.decide
# ---- book decision (band 0.95 to 0.995, spread <= 3c, size >= 10)
assert D(0.985, 0.99, 50, 50) == ("bet", "yes", 0.99, 50)
assert D(0.015, 0.02, 30, 5) == ("bet", "no", 0.985, 30)        # NO ask = 1 - yes bid, size = yes bid size
assert D(0.93, 0.95, 20, 20)[0] == "bet"                         # lower edge inclusive
assert D(0.99, 0.995, 20, 20)[0] == "bet"                        # upper edge inclusive
assert D(0.93, 0.9499, 20, 20)[0] == "out_of_band"
assert D(0.995, 0.996, 20, 20)[0] == "out_of_band"
assert D(0.04, 0.06, 20, 20) == ("bet", "no", 0.96, 20)          # NO ask = 1 - 0.04 = 0.96, 2c spread
assert D(0.04, 0.05, 20, 20) == ("bet", "no", 0.96, 20)
assert D(0.92, 0.951, 20, 20)[0] == "wide_spread"                # 3.1c
assert D(0.921, 0.951, 20, 20)[0] == "bet"                       # exactly 3c
assert D(0.985, 0.99, 50, 9.99)[0] == "thin"
assert D(0.015, 0.02, 9, 500)[0] == "thin"                       # NO side uses yes bid size
assert D(0.99, 0.99, 5, 5)[0] == "crossed"
assert D(None, 0.99, 5, 5)[0] == "no_quote"
assert D(0.0, 0.99, 5, 5)[0] == "no_quote"
assert D(0.5, 0.51, 5, 5)[0] == "out_of_band"
# both sides in band is impossible with a 3c spread at this band, but the check is kept
assert p.inband(0.95) and p.inband(0.995) and not p.inband(0.996) and not p.inband(0.9499)

# ---- fee: 10 at 0.99 -> ceil(0.693) = 1c; at 0.95 -> ceil(3.325) = 4c; at 0.981 -> 2c
assert p.fee(10, 0.99) == 0.01 and p.fee(10, 0.95) == 0.04 and p.fee(10, 0.981) == 0.02


# ---- path filter (research lib.fav_path, k=7, N=3, mode 'l')
def C(end, yb_l, yb_c, ya_h, ya_c=None):
    return {"end_period_ts": end,
            "yes_bid": {"low_dollars": None if yb_l is None else f"{yb_l:.4f}",
                        "close_dollars": None if yb_c is None else f"{yb_c:.4f}"},
            "yes_ask": {"high_dollars": None if ya_h is None else f"{ya_h:.4f}",
                        "close_dollars": f"{(ya_c or ya_h or 0.5):.4f}"}}


CT = 1797000000 - 1797000000 % 900
E0, E1, E2, E3 = CT - 420, CT - 480, CT - 540, CT - 600
good = [C(E3, 0.10, 0.10, 0.99), C(E2, 0.85, 0.97, 0.99), C(E1, 0.90, 0.97, 0.98), C(E0, 0.81, 0.97, 0.98)]
assert p.path_low(good, CT, "yes") == (0.81, 3)                  # E3 (4th candle back) is ignored
bad = good[:-1] + [C(E0, 0.79, 0.97, 0.98)]
assert p.path_low(bad, CT, "yes") == (0.79, 3)
assert p.f3_decide("bet", 0.79) == "path_fail" and p.f3_decide("bet", 0.80) == "bet"
assert p.f3_decide("bet", None) == "no_path" and p.f3_decide("thin", 0.99) == "thin"
# NO favoured uses 1 - yes_ask HIGH (not close, not low)
no = [C(E2, 0.01, 0.01, 0.05, 0.02), C(E1, 0.01, 0.01, 0.20, 0.02), C(E0, 0.01, 0.01, 0.03, 0.02)]
assert p.path_low(no, CT, "no") == (0.8, 3)
assert p.f3_decide("bet", p.path_low(no, CT, "no")[0]) == "bet"  # 1 - 0.20 = 0.80 exactly passes
no2 = no[:1] + [C(E1, 0.01, 0.01, 0.2001, 0.02)] + no[2:]
assert p.f3_decide("bet", p.path_low(no2, CT, "no")[0]) == "path_fail"
# candle with no yes_bid close is skipped (research skips when r[4] is None); missing candles skipped
skip = [C(E2, 0.10, None, 0.99), C(E0, 0.90, 0.95, 0.99)]
assert p.path_low(skip, CT, "yes") == (0.90, 1)
assert p.path_low([], CT, "yes") == (None, 0) and p.path_low(None, CT, "no") == (None, 0)

# ---- maintenance: Thursday 3:00 to 4:59 ET (decision time)
et = p.ET
assert p.is_maint(dt.datetime(2026, 12, 3, 3, 8, tzinfo=et))
assert p.is_maint(dt.datetime(2026, 12, 3, 4, 53, tzinfo=et))
assert not p.is_maint(dt.datetime(2026, 12, 3, 5, 8, tzinfo=et))
assert not p.is_maint(dt.datetime(2026, 12, 3, 2, 53, tzinfo=et))
assert not p.is_maint(dt.datetime(2026, 12, 2, 3, 8, tzinfo=et))

# ---- slip_net: 0.5c added, fee recomputed (research lib.bet)
r = {"ask": "0.9900", "result": "win"}
n, c = p.slip_net(r)
assert abs(c - (9.95 + p.fee(10, 0.995))) < 1e-9 and abs(n - (10 - c)) < 1e-9
r = {"ask": "0.9950", "result": "loss"}
assert abs(p.slip_net(r)[1] - (9.99 + p.fee(10, 0.999))) < 1e-9  # capped at 0.999


# ---- full slot with a mocked API: one F3 bet, one removed by the path filter, one thin, one out of band
close_t = dt.datetime.fromtimestamp(CT, dt.timezone.utc)
dec_t = close_t - dt.timedelta(seconds=p.LEAD)
assert not p.is_maint(dec_t)
clock = {"t": dec_t - dt.timedelta(seconds=100)}
p.now = lambda: clock["t"]
p.time.sleep = lambda s: clock.__setitem__("t", clock["t"] + dt.timedelta(seconds=s))
p.sleep_until = lambda t: clock.__setitem__("t", max(clock["t"], t))
tk = {"A": "KXGOLD15M-X-A", "B": "KXSILVER15M-X-B", "C": "KXWTI15M-X-C", "D": "KXNATGAS15M-X-D"}
books = {tk["A"]: ([["0.9700", "40"]], [["0.0200", "25"]]),     # yes bid .97, yes ask .98 (size 25): YES fav
         tk["B"]: ([["0.0100", "60"]], [["0.9700", "80"]]),     # yes bid .01, yes ask .03: NO ask .99, size 60
         tk["C"]: ([["0.9600", "40"]], [["0.0300", "5"]]),      # YES .97 but only 5 shown: thin
         tk["D"]: ([["0.5000", "40"]], [["0.4900", "5"]])}      # mid market
cand = {tk["A"]: [C(E2, 0.90, 0.95, 0.97), C(E1, 0.92, 0.96, 0.98), C(E0, 0.95, 0.97, 0.98)],
        tk["B"]: [C(E2, 0.01, 0.01, 0.05, 0.03), C(E1, 0.01, 0.01, 0.35, 0.03), C(E0, 0.01, 0.01, 0.04, 0.03)],
        tk["C"]: [C(E0, 0.96, 0.96, 0.97)], tk["D"]: [C(E0, 0.5, 0.5, 0.51)]}
calls = []
results = {}


def fake_get(path, params=None, tries=6):
    calls.append((path, dict(params or {}), p.iso(clock["t"])))
    if path == "/markets" and params.get("status") == "open":
        s = params["series_ticker"]
        ms = [{"ticker": v, "close_time": p.iso(close_t), "yes_bid_dollars": "0.5", "yes_ask_dollars": "0.6",
               "volume_fp": "1"} for v in tk.values() if v.startswith(s + "-")]
        ms.append({"ticker": s + "-OTHER", "close_time": p.iso(close_t + dt.timedelta(minutes=15))})
        return {"markets": ms}
    if path == "/markets/candlesticks":
        assert params["end_ts"] == CT - 420 and params["period_interval"] == 1
        assert clock["t"] >= dec_t + dt.timedelta(seconds=p.CANDLE_WAIT)   # never before the candle publishes
        return {"markets": [{"market_ticker": t, "candlesticks": cand[t]} for t in params["market_tickers"].split(",")]}
    if path.endswith("/orderbook"):
        t = path.split("/")[2]
        y, n_ = books[t]
        return {"orderbook_fp": {"yes_dollars": y, "no_dollars": n_}}
    if path == "/markets":   # settlement query
        return {"markets": [{"ticker": t, "result": results.get(t)} for t in tk.values()]}
    raise AssertionError(path)


p.get = fake_get
with tempfile.TemporaryDirectory() as d:
    slot = p.run_slot(close_t, d)
    assert slot["status"] == "OK" and slot["markets"] == 4, slot
    assert slot["bets"] == 1 and slot["bets_nofilter"] == 2, slot
    # list read happens before the decision, candles and books after
    lists = [c for c in calls if c[0] == "/markets"]
    assert all(c[2] < p.iso(dec_t) for c in lists) and len(lists) == 8
    bets = p.read_csv(os.path.join(d, "bets.csv"))
    nf = p.read_csv(os.path.join(d, "bets_nofilter.csv"))
    obs = {r["ticker"]: r for r in p.read_csv(os.path.join(d, "obs.csv"))}
    assert [b["ticker"] for b in bets] == [tk["A"]] and bets[0]["side"] == "yes" and bets[0]["ask"] == "0.9800"
    assert bets[0]["fee"] == "0.02" and bets[0]["cost"] == "9.8200" and bets[0]["size_at_ask"] == "25.0"
    assert sorted(b["ticker"] for b in nf) == sorted([tk["A"], tk["B"]])
    assert obs[tk["B"]]["decision"] == "bet" and obs[tk["B"]]["f3_decision"] == "path_fail"
    assert obs[tk["B"]]["path_low"] == "0.65" and obs[tk["B"]]["side"] == "no"
    assert obs[tk["A"]]["path_low"] == "0.9" and obs[tk["A"]]["f3_decision"] == "bet"
    assert obs[tk["C"]]["decision"] == "thin" and obs[tk["D"]]["decision"] == "out_of_band"
    assert 400 < float(obs[tk["A"]]["secs_to_close"]) <= 417
    # same slot again must not double-log a bet
    p.run_slot(close_t, d)
    assert len(p.read_csv(os.path.join(d, "bets.csv"))) == 1
    # settlement: A wins (YES), B (NO side) loses -> no-filter diagnostic shows the filter removed a loss
    clock["t"] = close_t + dt.timedelta(minutes=5)
    results.update({tk["A"]: "yes", tk["B"]: "yes"})
    p.settle(d)
    bets = p.read_csv(os.path.join(d, "bets.csv"))
    assert bets[0]["result"] == "win" and bets[0]["net"] == "0.1800"
    s = p.summarize(d)
    assert s["bets_settled"] == 1 and s["net"] == 0.18 and s["pass_bar"]["ALL_PASS"] is False
    rm = s["diagnostic_no_path_filter"]["removed_by_filter"]
    assert rm == {"bets_settled": 1, "losses": 1, "net": -9.91}, rm
    # maintenance slot is skipped without reads
    n0 = len(calls)
    th = dt.datetime(2026, 12, 3, 3, 30, tzinfo=et).astimezone(dt.timezone.utc)
    assert p.run_slot(th, d)["status"] == "SKIP_MAINT" and len(calls) == n0
    # late slot: reads start more than 60 s after decision -> LATE, no bets
    close2 = close_t + dt.timedelta(minutes=15)
    clock["t"] = close2 - dt.timedelta(seconds=p.LEAD - 90)
    assert p.run_slot(close2, d)["status"] == "LATE"

# ---- pass bar arithmetic on a synthetic log: 20 days x 20 bets at 0.98, one loss every other day
with tempfile.TemporaryDirectory() as d:
    rows = []
    start = dt.datetime(2026, 11, 1, tzinfo=dt.timezone.utc)
    for day in range(20):
        for i in range(20):
            win = not (day % 2 == 0 and i == 0)
            cost = 10 * 0.98 + p.fee(10, 0.98)
            rows.append({"slot_close_utc": p.iso(start + dt.timedelta(days=day, minutes=15 * i)), "series": "KXGOLD15M",
                         "ticker": f"T{day}-{i}", "side": "yes", "ask": "0.9800", "cost": f"{cost:.4f}",
                         "result": "win" if win else "loss", "net": f"{(10 if win else 0) - cost:.4f}"})
    p.write_csv(os.path.join(d, "bets.csv"), p.BET_F, rows)
    clock["t"] = start + dt.timedelta(days=21)
    s = p.summarize(d)
    pb = s["pass_bar"]
    assert s["bets_settled"] == 400 and pb["bets_at_least_300"] and pb["span_at_least_14_days"]
    # 390 wins x 0.18 - 10 x 9.82 = 70.2 - 98.2 = -28 -> fails return, keeps worst day > -40
    assert s["net"] == -28.0 and not pb["ret_above_0.3pct"] and pb["worst_day_better_than_minus_40"]
    assert not pb["ALL_PASS"]

print("all tests pass")
