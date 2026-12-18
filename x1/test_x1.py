#!/usr/bin/env python3
"""Offline tests for the X1 paper logger. No network. Run: python3 x1/test_x1.py"""
import datetime as dt, os, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import x1_paper as x  # noqa: E402

fails = 0


def check(name, cond):
    global fails
    if not cond:
        fails += 1
        print("FAIL", name)


# book walking
lv = [(0.40, 5), (0.41, 10), (0.45, 100)]
check("walk exact", abs(x.walk(lv, 5) - 0.40) < 1e-9)
check("walk two levels", abs(x.walk(lv, 10) - (5 * 0.40 + 5 * 0.41) / 10) < 1e-9)
check("walk too thin", x.walk(lv, 200) is None)
check("walk fractional", abs(x.walk([(0.5, 2.5), (0.6, 10)], 5) - (2.5 * 0.5 + 2.5 * 0.6) / 5) < 1e-9)

# fees
check("kalshi fee 10 at 0.50", abs(x.kalshi_fee(10, 0.50) - 0.18) < 1e-9)      # 0.175 -> ceil 0.18
check("kalshi fee 100 at 0.50", abs(x.kalshi_fee(100, 0.50) - 1.75) < 1e-9)
check("kalshi fee exact cent not bumped", abs(x.kalshi_fee(100, 0.20) - 1.12) < 1e-9)  # 1.12 exactly
check("poly fee 100 at 0.50", abs(x.poly_fee(100, 0.50) - 1.74) < 1e-9)          # 1.7375 -> 1.74
check("poly fee rebate", abs(x.poly_fee(100, 0.50, True) - 0.522) < 1e-6)

# hedge math: 0.45 + 0.52 = 0.97, fees at 10: poly 0.0695*10*.45*.55=0.172->0.17, kalshi 0.07*10*.52*.48=0.1747->0.18
h = x.hedge([(0.45, 50)], [(0.52, 50)], 10)
check("hedge net", abs(h["net"] - (10 * 0.03 - 0.17 - 0.18)) < 1e-9)
check("hedge edge", abs(h["edge"] - h["net"] / 10) < 1e-12)
check("hedge thin", x.hedge([(0.45, 5)], [(0.52, 50)], 10) is None)

# x1-1.2: cached Polymarket books are refused and every read uses a unique URL
check("cache HIT refused", x.cached_response({"cf-cache-status": "HIT", "age": "19"}))
check("cache MISS accepted", not x.cached_response({"cf-cache-status": "MISS"}))
check("cache DYNAMIC accepted", not x.cached_response({"cf-cache-status": "DYNAMIC"}))
check("old age refused", x.cached_response({"age": "12"}))
check("bad age refused", x.cached_response({"age": "x"}))
check("no headers accepted", not x.cached_response({}))
_u1, _u2 = x.poly_book_url("aec-nba-a-b-2026-12-17"), x.poly_book_url("aec-nba-a-b-2026-12-17")
check("book url unique", _u1 != _u2 and "?_=" in _u1)
_orig = x.http
x.http = lambda url, tries=6, agent="", want_headers=False: {"marketData": {"bids": [{"px": {"value": "0.40"}, "qty": "5"}], "offers": []}, "_headers": {"cf-cache-status": "HIT"}}
check("poly_book flags cached", x.poly_book("s") == {"cached": True})
check("read_books drops cached", x.read_books({"slug": "s"}, {"L": {"ticker": "a"}, "S": {"ticker": "b"}})[2] == "poly_cached")
x.http = _orig
check("opps logs snapshot time", "poly_tt" in x.OPP_F and "confirm_poly_tt" in x.TRADE_F)

# names and codes
check("code match", x.team_score(["Tampa Bay Buccaneers"], "tb", "Tampa Bay", "TB") == 2)
check("prefix with mascot", x.team_score(["Nashville Predators", "Predators"], "nas", "Nashville", "NSH", "Predators") == 2)
check("Kansas is not Kansas State", x.team_score(["Kansas State Wildcats"], "kst", "Kansas", "KU", "Wildcats") == 0)
check("Florida is not Florida Atlantic", x.team_score(["Florida Atlantic Owls"], "fau", "Florida", "FLA", "Owls") == 0)
check("NC is not NC A&T", x.team_score(["North Carolina A&T Aggies"], "ncat", "North Carolina", "UNC", "Aggies") == 0)
check("one-letter city form", x.team_score(["Los Angeles Chargers"], "lac2", "Los Angeles C", "LACX") == 2)
check("one-letter wrong team", x.team_score(["Los Angeles Rams"], "lar2", "Los Angeles C", "LACX") == 0)
check("St. = State", x.team_score(["Murray State"], "murst", "Murray St.", "MURR") == 2)
check("apostrophe", x.team_score(["Hawai'i"], "hawaii", "Hawaii", "HAW") == 2)
check("no match", x.team_score(["Gonzaga"], "gnzg", "Creighton", "CREI") == 0)
check("kalshi date", x.kalshi_date("KXNFLGAME-26DEC13TBBAL") == dt.date(2026, 12, 13))
check("kalshi date bad", x.kalshi_date("KXNFLGAME-XX") is None)


def pg(L, la, S, sa, d=dt.date(2026, 12, 13)):
    return {"L_name": L, "L_names": [L], "L_abbr": la, "S_name": S, "S_names": [S], "S_abbr": sa, "date": d}


def ke(ev, d, a, b):
    return {"event": ev, "date": d, "markets": [{"ticker": ev + "-" + a[0], "code": a[0], "name": a[1]},
                                                 {"ticker": ev + "-" + b[0], "code": b[0], "name": b[1]}]}


D = dt.date(2026, 12, 13)
kev = [ke("E1", D, ("BAL", "Baltimore"), ("TB", "Tampa Bay")), ke("E2", D, ("KC", "Kansas City"), ("CIN", "Cincinnati"))]
e, m, sc = x.match_game(pg("Tampa Bay Buccaneers", "tb", "Baltimore Ravens", "bal"), kev)
check("match finds event", e and e["event"] == "E1")
check("match maps long team", m and m["L"]["code"] == "TB" and m["S"]["code"] == "BAL")
e, m, sc = x.match_game(pg("Tampa Bay Buccaneers", "tb", "Baltimore Ravens", "bal", dt.date(2026, 12, 20)), kev)
check("date too far", e is None)
# ambiguous: same pair listed twice on two different days within 1 day, neither on the Polymarket date
kev2 = [ke("A", dt.date(2026, 12, 12), ("BAL", "Baltimore"), ("TB", "Tampa Bay")),
        ke("B", dt.date(2026, 12, 14), ("BAL", "Baltimore"), ("TB", "Tampa Bay"))]
e, m, sc = x.match_game(pg("Tampa Bay Buccaneers", "tb", "Baltimore Ravens", "bal"), kev2)
check("ambiguous refused", e is None and sc == "ambiguous")
# both permutations possible (e.g. two teams with the same city prefix) -> refused
kev3 = [ke("C", D, ("X1", "Iowa"), ("X2", "Iowa"))]
e, m, sc = x.match_game(pg("Iowa Hawkeyes", "a1", "Iowa State", "a2"), kev3)
check("double permutation refused", e is None)

# directions: NFL drops the Kalshi YES legs (tie risk)
pb = {"buyL": [(0.45, 100)], "buyS": [(0.56, 100)]}
kb = {"L": {"buyYES": [(0.45, 100)], "buyNO": [(0.56, 100)]}, "S": {"buyYES": [(0.49, 100)], "buyNO": [(0.56, 100)]}}
dn = x.directions({"tie": True}, pb, kb, keep_all=True)
check("nfl keeps YES legs (Kalshi ties settle 0.50)", any(d["kside"] == "yes" for d in dn) and len(dn) == 4)
dn = x.directions({"tie": False}, pb, kb)
dd = {d["direction"]: d for d in dn}
check("nba picks cheaper kalshi leg", dd["polyL_kalS"]["kside"] == "yes")  # YES S 0.49 < NO L 0.56
# gross 6c, fees about 3.5c at these prices
check("flag found at 0.45+0.49", dd["polyL_kalS"]["best"] is not None and dd["polyL_kalS"]["best"]["c"] == 100)
check("no flag other way", dd["polyS_kalL"]["best"] is None)
# sanity: both Kalshi markets agree and orientation provable
pbk = {"bid": 0.44, "ask": 0.45}
good = {"L": {"yes_bid": 0.44, "yes_ask": 0.46}, "S": {"yes_bid": 0.54, "yes_ask": 0.56}}
check("sanity ok", x.sanity(pbk, good)[0])
swapped = {"L": {"yes_bid": 0.54, "yes_ask": 0.56}, "S": {"yes_bid": 0.44, "yes_ask": 0.46}}
check("sanity refuses swapped", not x.sanity(pbk, swapped)[0])
near50 = {"L": {"yes_bid": 0.49, "yes_ask": 0.51}, "S": {"yes_bid": 0.49, "yes_ask": 0.51}}
check("sanity refuses unprovable 50/50", not x.sanity({"bid": 0.49, "ask": 0.51}, near50)[0])
# kalshi fee per level is at least the single-order fee
f = [(0.40, 3), (0.41, 7)]
check("kalshi fee per level conservative", x.kalshi_fee_levels(f) >= x.kalshi_fee(10, 0.407))
check("2c gross is not enough after fees", x.hedge([(0.45, 100)], [(0.53, 100)], 100)["edge"] < 0)

# settlement: mock http
calls = {}


def fake_http(url, **k):
    if "settlement" in url:
        return {"settlement": calls["pset"]}
    return {"market": {"status": "finalized", "settlement_value_dollars": str(calls["kval"])}}


x.http = fake_http
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "trades.csv")
    base = {"utc": "2026-12-01T00:00:00Z", "league": "NBA", "poly_slug": "s", "kalshi_event": "E",
            "kalshi_ticker": "E-S", "contracts": "10", "cost": "9.80", "net_expected": "0.20",
            "game_start_utc": "2026-12-01T00:00:00Z", "status": "OPEN"}
    rows = [dict(base, poly_leg="L", kalshi_side="yes"), dict(base, poly_leg="L", kalshi_side="yes", league="NFL")]
    x.write_rows(p, x.TRADE_F, rows[:1])
    calls.update(pset=1, kval=0.0)      # long team won on Polymarket, Kalshi YES on the other team lost
    x.settle(d)
    r = x.read_rows(p)[0]
    check("settle ok", r["status"] == "OK" and abs(float(r["net"]) - 0.20) < 1e-6)
    x.write_rows(p, x.TRADE_F, rows[1:])
    calls.update(pset=0.5, kval=0.5)     # NFL tie: both venues settle 0.50 a team -> hedge pays 1
    x.settle(d)
    r = x.read_rows(p)[0]
    check("settle tie ok", r["status"] == "OK" and r["payout"] == "10.00")
    x.write_rows(p, x.TRADE_F, rows[1:])
    calls.update(pset=0.6, kval=0.3)     # postponed: two different fair prices -> payout 0.6+0.3 < 1
    x.settle(d)
    r = x.read_rows(p)[0]
    check("settle mismatch on different fair prices", r["status"] == "MISMATCH")
    x.write_rows(p, x.TRADE_F, [dict(base, poly_leg="S", kalshi_side="no", kalshi_ticker="E-S")])
    calls.update(pset=0.0, kval=1.0)   # short team won; Kalshi NO on short team lost -> payout 1 from Polymarket
    x.settle(d)
    r = x.read_rows(p)[0]
    check("settle short leg", r["status"] == "OK" and r["payout"] == "10.00")

# book parsing from saved live shapes
x.http = lambda url, **k: {"marketData": {"bids": [{"px": {"value": "0.44"}, "qty": "10"}, {"px": None, "qty": "5"}],
                                           "offers": [{"px": {"value": "0.46"}, "qty": "7.5"}], "state": "MARKET_STATE_OPEN"}}
b = x.poly_book("s")
check("poly book parse", b["buyL"] == [(0.46, 7.5)] and abs(b["buyS"][0][0] - 0.56) < 1e-9 and b["bid"] == 0.44)
x.http = lambda url, **k: {"orderbook_fp": {"yes_dollars": [["0.40", "5"], ["0.42", "9"]], "no_dollars": [["0.55", "3"]]}}
b = x.kalshi_book("t")
check("kalshi book parse", abs(b["buyYES"][0][0] - 0.45) < 1e-9 and abs(b["buyNO"][0][0] - 0.58) < 1e-9
      and b["yes_bid"] == 0.42 and abs(b["yes_ask"] - 0.45) < 1e-9)
print("OK, all tests passed" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
