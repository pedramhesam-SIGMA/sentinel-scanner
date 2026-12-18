#!/usr/bin/env python3
"""SENTINEL X1 paper logger: Kalshi vs Polymarket US price-gap watcher. READ-ONLY.

Public market data only (Kalshi trade-api v2, Polymarket US gateway). No key, no account, no orders.

Frozen rule X1 (doc 140, frozen before any logged data):
  Games: full-game winner (moneyline) markets listed on BOTH venues for NFL, NBA, NHL, men's college basketball and
  college football. A game is matched only when the same date (+-1 day) and BOTH teams map one to one (code or name).
  Every scan (60 s) for each matched game, on the LIVE order books, cost to own each team on each venue:
    Polymarket US: one instrument per game. Own the "long" team = buy at the offers. Own the other team = sell the
    long instrument, cost 1 - bid.
    Kalshi: one market per team. Own team X = YES on X (cost 1 - best NO bid) or NO on the other team
    (cost 1 - best YES bid).
  A hedge owns team A on one venue and team B on the other. It pays $1 a contract whatever happens, except where the
  two venues' rules differ. Checked Dec 12, 2026: an NFL tie settles $0.50 a team on both venues; a game moved more
  than 48 hours settles at a "fair price" on both, which need not agree. Settlement uses each venue's settled value.
  Net edge per contract at C contracts = 1 - avg cost leg 1 - avg cost leg 2 - fees / C, walking both books.
  Fees (standard, no rebates): Kalshi taker ceil(0.07 x C x p x (1-p)) to the cent; Polymarket US API taker
  0.0695 x C x p x (1-p) rounded to the cent. A second figure with the 70% Polymarket API rebate (to Dec 31, 2026)
  is logged as a diagnostic only.
  FLAG: net edge at 10 contracts >= 1.0c, both Kalshi markets' mids within 0.10 of the Polymarket mid for that team,
  orientation provable by prices, the three book reads done within 2 s, both markets open. CONFIRM: re-read both books 10 s later. PERSIST if the edge at 10 contracts is
  still >= 1.0c. A persisting flag is a paper trade at the largest size in 10, 25, 50, 100 with edge >= 1.0c at the
  confirm read (mid checks repeated). One EPISODE per game and direction: a new one only after a later scan saw that
  gap closed. Hold both legs to settlement and check that
  the hedge paid what it should (a shortfall is a SETTLEMENT MISMATCH).

Usage: python3 x1_paper.py LOGDIR [--minutes N] [--interval S] [--once]
  LOGDIR/scans.csv    one row per scan: coverage, errors, gap histogram
  LOGDIR/matches.csv  one row per matched or unmatched game, first time seen
  LOGDIR/near.csv     every book evaluation with net edge >= -1.0c (near misses and flags)
  LOGDIR/opps.csv     every flag with its confirm read
  LOGDIR/trades.csv   paper trades (episodes) with settlement result
  LOGDIR/summary.json running totals and the pass bar
After every 5 scans the optional hook LOGDIR/../commit.sh is run (the GitHub workflow uses it to push the log).
"""
import csv, datetime as dt, json, math, os, random, re, subprocess, sys, time, urllib.parse, urllib.request

VERSION = "x1-1.2"
KB = "https://api.elections.kalshi.com/trade-api/v2"
PB = "https://gateway.polymarket.us"
LEAGUES = [  # (name, polymarket league slug, kalshi series, tie possible)
    ("NFL", "nfl", "KXNFLGAME", True),
    ("NBA", "nba", "KXNBAGAME", False),
    ("NHL", "nhl", "KXNHLGAME", False),
    ("CBB", "cbb", "KXNCAAMBGAME", False),
    ("CFB", "cfb", "KXNCAAFGAME", False),
]
SIZES = [10, 25, 50, 100]
FLAG_EDGE = 0.010
NEAR_EDGE = -0.010
MAX_MID_GAP = 0.10
SCREEN_EDGE = -0.020       # list quotes: read live books only when the crude edge is at least -2c
MAX_BOOKS = 25             # games whose live books are read per scan, best crude edge first
CONFIRM_S = 10
MAX_SPAN_S = 2.0           # the three book reads must finish within 2 s
KALSHI_LIST_S = 300        # Kalshi event lists are refreshed every 5 minutes (rate budget)
NEAR_CAP = 20000
K_THETA, P_THETA, P_REBATE = 0.07, 0.0695, 0.70
WINDOW_BEFORE_H, WINDOW_AFTER_H = 36, 6   # games starting within 36 h, or started up to 6 h ago
PASS_DAYS, PASS_EPISODES, PASS_NET, PASS_COVER = 10, 30, 50.0, 0.90
EPS = 1e-9
FINAL = {"F", "FT", "FINAL", "F/OT", "F/SO", "POST", "ENDED"}
MON = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}

SCAN_F = ["scan_utc", "status", "secs", "poly_games", "kalshi_events", "matched", "unmatched", "books_read",
          "errors", "evals", "edge_ge_0", "edge_ge_05c", "edge_ge_1c", "flags", "persist", "trades", "version"]
MATCH_F = ["first_seen_utc", "league", "poly_slug", "poly_long", "poly_short", "kalshi_event", "kalshi_long_mkt",
           "kalshi_short_mkt", "score", "status"]
NEAR_F = ["utc", "league", "poly_slug", "live", "direction", "poly_leg", "poly_px10", "kalshi_leg", "kalshi_px10",
          "edge10", "edge10_rebate", "best_size", "best_net", "poly_mid", "kalshi_mid", "read_span_s", "flag"]
OPP_F = ["utc", "league", "poly_slug", "kalshi_event", "live", "direction", "poly_leg", "kalshi_leg", "edge10",
         "best_size", "read_span_s", "confirm_utc", "confirm_edge10", "confirm_span_s", "persist", "trade", "reason", "poly_cache", "poly_tt", "confirm_poly_tt"]
TRADE_F = ["utc", "league", "poly_slug", "kalshi_event", "live", "direction", "poly_leg", "kalshi_ticker",
           "kalshi_side", "contracts", "poly_avg", "kalshi_avg", "poly_fee", "kalshi_fee", "cost", "net_expected",
           "net_expected_rebate", "game_start_utc", "poly_settle", "kalshi_result", "payout", "net", "status",
           "settled_utc", "note", "poly_tt", "confirm_poly_tt"]


def now():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_t(s):
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def http(url, tries=6, agent="sentinel-x1-paper", want_headers=False):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": agent, "Accept": "application/json",
                                                       "Cache-Control": "no-cache"})
            resp = urllib.request.urlopen(req, timeout=15)
            d = json.load(resp)
            if want_headers and isinstance(d, dict):
                d["_headers"] = {k.lower(): v for k, v in resp.headers.items()}
            return d
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {"_err": "404"}
            err = "HTTP %d" % e.code
        except Exception as e:
            err = str(e)[:100]
        if i == tries - 1:
            return {"_err": err}
        time.sleep(min(8, 0.6 * 2 ** i) + random.random() * 0.3)


def fnum(x):
    try:
        if isinstance(x, dict):
            x = x.get("value")
        return float(x)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- matching

def norm(s):
    s = (s or "").lower().replace("&", " and ").replace("'", "").replace("’", "")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    words = [{"st": "state", "univ": "university", "u": "university"}.get(w, w) for w in s.split()]
    return " ".join(words)


def team_score(p_names, p_abbr, k_name, k_code, alias=None):
    """2 = match (code, or a Polymarket name against the Kalshi name), 0 = no match."""
    if isinstance(p_names, str):
        p_names = [p_names]
    mascots = [m for m in list(p_names) + [alias] if m]   # a short name that ends a longer name is the mascot
    return max(name_score(n, p_abbr, k_name, k_code, m) for n in p_names for m in mascots)


def name_score(p_name, p_abbr, k_name, k_code, alias=None):
    if p_abbr and k_code and p_abbr.lower() == k_code.lower():
        return 2
    a, b = norm(p_name), norm(k_name)
    if not a or not b:
        return 0
    if a == b:
        return 2
    # a prefix counts only when the extra words are the team's mascot ("Nashville" + "Predators"), so
    # "Kansas" never matches "Kansas State Wildcats"
    al = norm(alias)
    if al and al != a and a.endswith(" " + al) and a[:-len(al) - 1] == b:
        return 2
    # Kalshi shortens a second team of a city to one letter, e.g. "Los Angeles C" for the Chargers
    bw, aw = b.split(), a.split()
    if len(bw) >= 2 and len(bw[-1]) == 1 and len(aw) > len(bw) - 1 and aw[:len(bw) - 1] == bw[:-1] \
            and aw[len(bw) - 1].startswith(bw[-1]):
        return 2
    return 0


def kalshi_date(event_ticker):
    m = re.search(r"-(\d\d)([A-Z]{3})(\d\d)", event_ticker or "")
    if not m or m.group(2) not in MON:
        return None
    try:
        return dt.date(2000 + int(m.group(1)), MON[m.group(2)], int(m.group(3)))
    except ValueError:
        return None


def match_game(pg, kevents):
    """Return (kalshi_event, {"L": kmarket, "S": kmarket}, score) or (None, None, reason)."""
    found = []
    for ke in kevents:
        if ke["date"] is None or pg["date"] is None or abs((ke["date"] - pg["date"]).days) > 1:
            continue
        if len(ke["markets"]) != 2:
            continue
        m1, m2 = ke["markets"]
        opts = []
        for a, b in ((m1, m2), (m2, m1)):
            sl = team_score(pg.get("L_names") or pg["L_name"], pg["L_abbr"], a["name"], a["code"], pg.get("L_alias"))
            ss = team_score(pg.get("S_names") or pg["S_name"], pg["S_abbr"], b["name"], b["code"], pg.get("S_alias"))
            if sl >= 2 and ss >= 2:
                opts.append((sl + ss, a, b))
        if len(opts) == 1:
            found.append((opts[0][0], ke, opts[0][1], opts[0][2]))
    if not found:
        return None, None, "no_match"
    if len(found) > 1:
        same_day = [x for x in found if x[1]["date"] == pg["date"]]
        if len(same_day) != 1:
            return None, None, "ambiguous"
        found = same_day
    sc, ke, a, b = found[0]
    return ke, {"L": a, "S": b}, sc


# ---------------------------------------------------------------- data

def names(side):
    t = side.get("team") or {}
    out = [x for x in (t.get("safeName"), t.get("name"), t.get("alias"), side.get("description")) if x]
    return out or [""]


def poly_games(slug, league, tie, t_now, errs):
    out, offset = [], 0
    while offset < 600:
        d = http("%s/v2/leagues/%s/events?%s" % (PB, slug, urllib.parse.urlencode({"limit": 100, "offset": offset})))
        if "_err" in d:
            errs.append("poly %s %s" % (slug, d["_err"]))
            break
        evs = d.get("events") or []
        for e in evs:
            period = str(e.get("period") or "NS").upper()
            if e.get("ended") or e.get("closed") or not e.get("active", True) or period in FINAL:
                continue
            st = parse_t(e.get("startTime") or e.get("startDate") or "")
            if st is None or st > t_now + dt.timedelta(hours=WINDOW_BEFORE_H) or \
                    st < t_now - dt.timedelta(hours=WINDOW_AFTER_H):
                continue
            ml = [m for m in e.get("markets") or [] if m.get("sportsMarketTypeV2") == "SPORTS_MARKET_TYPE_MONEYLINE"
                  and not m.get("closed")]
            if len(ml) != 1:
                continue
            m = ml[0]
            sides = m.get("marketSides") or []
            L = [s for s in sides if s.get("long")]
            S = [s for s in sides if not s.get("long")]
            if len(L) != 1 or len(S) != 1:
                continue
            md = re.search(r"(\d{4})-(\d\d)-(\d\d)$", e.get("slug", ""))
            out.append({
                "league": league, "tie": tie, "ev_slug": e.get("slug"), "slug": m.get("slug"),
                "date": dt.date(int(md.group(1)), int(md.group(2)), int(md.group(3))) if md else None,
                "start": st, "live": bool(e.get("live")) or period not in ("NS", ""), "status": m.get("status"),
                "L_name": names(L[0])[0], "L_names": names(L[0]),
                "L_abbr": (L[0].get("team") or {}).get("abbreviation"),
                "L_alias": (L[0].get("team") or {}).get("alias"),
                "S_name": names(S[0])[0], "S_names": names(S[0]),
                "S_abbr": (S[0].get("team") or {}).get("abbreviation"),
                "S_alias": (S[0].get("team") or {}).get("alias"),
                "bid": fnum(m.get("bestBidQuote")), "ask": fnum(m.get("bestAskQuote")),
            })
        if len(evs) < 100:
            break
        offset += 100
    return out


def kalshi_events(series, errs):
    out, cursor = [], None
    for _ in range(10):
        q = {"series_ticker": series, "status": "open", "with_nested_markets": "true", "limit": 200}
        if cursor:
            q["cursor"] = cursor
        d = http("%s/events?%s" % (KB, urllib.parse.urlencode(q)))
        if "_err" in d:
            errs.append("kalshi %s %s" % (series, d["_err"]))
            break
        for e in d.get("events") or []:
            mk = []
            for m in e.get("markets") or []:
                mk.append({"ticker": m.get("ticker"), "code": (m.get("ticker") or "").rsplit("-", 1)[-1],
                           "name": m.get("yes_sub_title") or "", "status": m.get("status"),
                           "yes_bid": fnum(m.get("yes_bid_dollars")), "yes_ask": fnum(m.get("yes_ask_dollars"))})
            out.append({"event": e.get("event_ticker"), "date": kalshi_date(e.get("event_ticker")), "markets": mk})
        cursor = d.get("cursor")
        if not cursor:
            break
    return out


def poly_book_url(slug):
    """x1-1.2: a unique query per read. The plain URL is served from a 30-second CDN cache (found Dec 17, 2026:
    cache HIT with a frozen book), which made stale Polymarket prices look like gaps against fresh Kalshi prices."""
    return "%s/v1/markets/%s/book?_=%d%04d" % (PB, slug, int(time.time() * 1000), random.randint(0, 9999))


def cached_response(headers):
    """True when the response headers say the body came from a cache (never use such a book)."""
    h = headers or {}
    if str(h.get("cf-cache-status", "")).upper() in ("HIT", "STALE", "UPDATING", "REVALIDATED"):
        return True
    try:
        return float(h.get("age", 0) or 0) > 1.0
    except (TypeError, ValueError):
        return True


def poly_book(slug):
    d = http(poly_book_url(slug), tries=2, want_headers=True)
    if "_err" in d:
        return None
    hd = d.get("_headers") or {}
    if cached_response(hd):
        return {"cached": True}
    md = d.get("marketData") or {}
    bids = [(fnum(x.get("px")), fnum(x.get("qty"))) for x in md.get("bids") or []]
    offers = [(fnum(x.get("px")), fnum(x.get("qty"))) for x in md.get("offers") or []]
    bids = sorted([b for b in bids if b[0] is not None and b[1] and b[1] > 0], key=lambda x: -x[0])
    offers = sorted([o for o in offers if o[0] is not None and o[1] and o[1] > 0], key=lambda x: x[0])
    return {"buyL": offers, "buyS": [(1 - p, q) for p, q in bids], "state": md.get("state"),
            "bid": bids[0][0] if bids else None, "ask": offers[0][0] if offers else None,
            "cached": False, "cache": str(hd.get("cf-cache-status", "")), "tt": str(md.get("transactTime") or "")}


def kalshi_book(ticker):
    d = http("%s/markets/%s/orderbook?depth=20" % (KB, ticker), tries=2)
    if "_err" in d:
        return None
    ob = d.get("orderbook_fp") or {}
    yes = [(fnum(p), fnum(q)) for p, q in ob.get("yes_dollars") or []]
    no = [(fnum(p), fnum(q)) for p, q in ob.get("no_dollars") or []]
    yes = sorted([x for x in yes if x[0] is not None and x[1] and x[1] > 0], key=lambda x: -x[0])
    no = sorted([x for x in no if x[0] is not None and x[1] and x[1] > 0], key=lambda x: -x[0])
    return {"buyYES": [(1 - p, q) for p, q in no], "buyNO": [(1 - p, q) for p, q in yes],
            "yes_bid": yes[0][0] if yes else None, "yes_ask": (1 - no[0][0]) if no else None}


# ---------------------------------------------------------------- math

def fills(levels, c):
    """[(price, qty)] taken to buy c contracts from ascending levels; None if the book is too thin."""
    need, out = c, []
    for p, q in levels:
        take = min(need, q)
        out.append((p, take))
        need -= take
        if need <= EPS:
            return out
    return None


def walk(levels, c):
    """Average price to buy c contracts from ascending (price, qty) levels; None if the book is too thin."""
    f = fills(levels, c)
    return None if f is None else sum(p * q for p, q in f) / c


def kalshi_fee_levels(f):
    """Conservative: Kalshi fee rounded up per price level filled."""
    return round(sum(kalshi_fee(q, p) for p, q in f), 2)


def kalshi_fee(c, p):
    return math.ceil(round(K_THETA * c * p * (1 - p) * 100, 6)) / 100.0


def poly_fee(c, p, rebate=False):
    fee = round(P_THETA * c * p * (1 - p), 2)
    return round(fee * (1 - P_REBATE), 4) if rebate else fee


def hedge(poly_levels, k_levels, c):
    pa, kfl = walk(poly_levels, c), fills(k_levels, c)
    if pa is None or kfl is None:
        return None
    ka = sum(p * q for p, q in kfl) / c
    pf, kf = poly_fee(c, pa), kalshi_fee_levels(kfl)
    net = c * (1 - pa - ka) - pf - kf
    net_r = c * (1 - pa - ka) - poly_fee(c, pa, True) - kf
    return {"c": c, "pa": pa, "ka": ka, "pf": pf, "kf": kf, "net": net, "edge": net / c, "edge_r": net_r / c,
            "cost": c * (pa + ka) + pf + kf}


def directions(g, pb, kb, keep_all=False):
    """All cross-venue hedges for one game. kb = {"L": book of Kalshi market for the long team, "S": ...}."""
    out = []
    # own L on Polymarket, own S on Kalshi (YES on S, or NO on L which is tie-safe)
    legs = [("polyL_kalS", "L", pb["buyL"], "S", "yes", kb["S"]["buyYES"]),
            ("polyL_kalS", "L", pb["buyL"], "L", "no", kb["L"]["buyNO"]),
            ("polyS_kalL", "S", pb["buyS"], "L", "yes", kb["L"]["buyYES"]),
            ("polyS_kalL", "S", pb["buyS"], "S", "no", kb["S"]["buyNO"])]
    for name, pleg, plev, kteam, kside, klev in legs:
        h10 = hedge(plev, klev, 10)
        best = None
        for c in SIZES:
            h = hedge(plev, klev, c)
            if h and h["edge"] >= FLAG_EDGE - EPS and (best is None or h["net"] > best["net"]):
                best = h
        out.append({"direction": name, "poly_leg": pleg, "kteam": kteam, "kside": kside, "h10": h10, "best": best,
                    "plev": plev, "klev": klev})
    if keep_all:
        return out
    # keep the cheaper Kalshi leg per direction
    keep = {}
    for r in out:
        e = r["h10"]["edge"] if r["h10"] else -9
        if r["direction"] not in keep or e > (keep[r["direction"]]["h10"]["edge"] if keep[r["direction"]]["h10"]
                                              else -9):
            keep[r["direction"]] = r
    return list(keep.values())


def mid(b, a):
    return (b + a) / 2 if b is not None and a is not None else None


def crude_edge(g, ke_map):
    """Screen with list quotes (may be stale): best of the two directions, before fees."""
    kl, ks = ke_map["L"], ke_map["S"]
    best = -9
    if g["ask"] is not None:
        c = [x for x in [ks["yes_ask"], (1 - kl["yes_bid"]) if kl["yes_bid"] is not None else None] if x is not None]
        if c:
            best = max(best, 1 - g["ask"] - min(c))
    if g["bid"] is not None:
        c = [x for x in [kl["yes_ask"], (1 - ks["yes_bid"]) if ks["yes_bid"] is not None else None] if x is not None]
        if c:
            best = max(best, 1 - (1 - g["bid"]) - min(c))
    return best


# ---------------------------------------------------------------- logging

def append(path, fields, row):
    new = not os.path.exists(path)
    with open(path, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in fields})


def read_rows(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="") as fh:
        return list(csv.DictReader(fh))


def write_rows(path, fields, rows):
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
    os.replace(tmp, path)


def r4(x):
    return "" if x is None else "%.4f" % x


# ---------------------------------------------------------------- settlement

def leg_pay(r, pset, kval):
    ppay = pset if r["poly_leg"] == "L" else 1 - pset
    kpay = kval if r["kalshi_side"] == "yes" else 1 - kval
    return ppay, kpay


def settle(logdir):
    """Score OPEN paper trades from each venue's settled value (handles 0.50 ties and fair-price settlements)."""
    path = os.path.join(logdir, "trades.csv")
    rows = read_rows(path)
    changed = False
    t = now()
    for r in rows:
        if r.get("status") not in ("OPEN", ""):
            continue
        st = parse_t(r.get("game_start_utc") or "")
        if st and t < st + dt.timedelta(hours=2):
            continue
        ps = http("%s/v1/markets/%s/settlement" % (PB, r["poly_slug"]))
        km = http("%s/markets/%s" % (KB, r["kalshi_ticker"]))
        pset = fnum(ps.get("settlement")) if "_err" not in ps else None
        m = (km.get("market") or {}) if "_err" not in km else {}
        kval = None
        if m.get("status") in ("settled", "finalized", "determined"):
            kval = fnum(m.get("settlement_value_dollars"))
            if kval is None and m.get("result") in ("yes", "no"):
                kval = 1.0 if m["result"] == "yes" else 0.0
        if pset is None or kval is None:
            if st and t > st + dt.timedelta(days=4):
                r["status"] = "STUCK"
                r["note"] = "poly=%s kalshi status=%s result=%s value=%s" % (
                    ps.get("_err", ps.get("settlement")), m.get("status"), m.get("result"),
                    m.get("settlement_value_dollars"))
                changed = True
            continue
        c = float(r["contracts"])
        ppay, kpay = leg_pay(r, pset, kval)
        payout = c * (ppay + kpay)
        r.update({"poly_settle": "%.4f" % pset, "kalshi_result": "%.4f" % kval, "payout": "%.2f" % payout,
                  "net": "%.4f" % (payout - float(r["cost"])), "settled_utc": iso(t),
                  "status": "OK" if ppay + kpay >= 1 - 1e-6 else "MISMATCH"})
        changed = True
    if changed:
        write_rows(path, TRADE_F, rows)


def summary(logdir):
    trades = read_rows(os.path.join(logdir, "trades.csv"))
    scans = read_rows(os.path.join(logdir, "scans.csv"))
    opps = read_rows(os.path.join(logdir, "opps.csv"))
    days = sorted({r["utc"][:10] for r in trades})
    settled = [r for r in trades if r.get("status") in ("OK", "MISMATCH")]
    mism = [r for r in trades if r.get("status") == "MISMATCH"]
    stuck = [r for r in trades if r.get("status") == "STUCK"]
    open_ = [r for r in trades if r.get("status") == "OPEN"]
    # realized net for settled trades, expected net only for trades still open; STUCK counts as a full loss of cost
    net_bar = sum(float(r["net"]) for r in settled if r.get("net")) + \
        sum(float(r["net_expected"]) for r in open_ if r.get("net_expected")) - \
        sum(float(r["cost"]) for r in stuck if r.get("cost"))
    ok_scans = [s for s in scans if s.get("status") == "OK"]
    first = parse_t(scans[0]["scan_utc"]) if scans else None
    span_min = (now() - first).total_seconds() / 60 if first else 0
    cover = min(1.0, len(ok_scans) / span_min) if span_min > 30 else None
    s = {
        "version": VERSION, "updated_utc": iso(now()), "first_scan_utc": scans[0]["scan_utc"] if scans else None,
        "scans": len(scans), "scans_ok": len(ok_scans), "coverage": cover, "flags": len(opps),
        "persisted": sum(1 for o in opps if o.get("persist") == "1"),
        "episodes": len(trades), "episodes_live": sum(1 for r in trades if r.get("live") == "1"),
        "distinct_games": len({r["poly_slug"] for r in trades}), "episode_days": len(days),
        "paper_net_expected": round(sum(float(r["net_expected"] or 0) for r in trades), 2),
        "paper_net_for_bar": round(net_bar, 2), "settled": len(settled),
        "settled_net": round(sum(float(r["net"]) for r in settled if r.get("net")), 2),
        "mismatches": len(mism), "stuck": len(stuck), "open": len(open_), "by_league": {},
        "pass_bar": {
            "rule": "by day 28: >= %d episodes on >= %d days, paper net >= $%.0f (standard fees; realized where "
                    "settled), zero settlement mismatches and zero stuck trades, coverage >= %.0f%%" % (
                        PASS_EPISODES, PASS_DAYS, PASS_NET, PASS_COVER * 100),
            "episodes_ok": len(trades) >= PASS_EPISODES, "days_ok": len(days) >= PASS_DAYS,
            "net_ok": net_bar >= PASS_NET, "mismatch_ok": not mism and not stuck,
            "coverage_ok": cover is not None and cover >= PASS_COVER}}
    for r in trades:
        b = s["by_league"].setdefault(r["league"], {"episodes": 0, "net_expected": 0.0})
        b["episodes"] += 1
        b["net_expected"] = round(b["net_expected"] + float(r["net_expected"] or 0), 2)
    with open(os.path.join(logdir, "summary.json"), "w") as fh:
        json.dump(s, fh, indent=1, default=str)
    return s


# ---------------------------------------------------------------- scan

def load_state(logdir):
    p = os.path.join(logdir, "state.json")
    try:
        with open(p) as fh:
            st = json.load(fh)
    except Exception:
        st = {}
    st.setdefault("seen", {})
    st.setdefault("open_gap", {})
    st.setdefault("near_rows", 0)
    return st


def save_state(logdir, st):
    cut = iso(now() - dt.timedelta(days=7))
    st["seen"] = {k: v for k, v in st["seen"].items() if v >= cut}
    p = os.path.join(logdir, "state.json")
    with open(p + ".tmp", "w") as fh:
        json.dump(st, fh)
    os.replace(p + ".tmp", p)


def read_books(g, km):
    """The three books, read back to back. None if any read fails or they took more than MAX_SPAN_S."""
    t0 = time.time()
    pb = poly_book(g["slug"])
    if pb and pb.get("cached"):
        return None, time.time() - t0, "poly_cached"
    kl = kalshi_book(km["L"]["ticker"]) if pb else None
    ks = kalshi_book(km["S"]["ticker"]) if kl else None
    span = time.time() - t0
    if not pb or not kl or not ks:
        return None, span, "read_failed"
    if span > MAX_SPAN_S:
        return None, span, "slow_read"
    return (pb, {"L": kl, "S": ks}), span, ""


def sanity(pb, kb):
    """Both Kalshi markets agree with Polymarket for the same team within 0.10, and prices prove the orientation."""
    pm = mid(pb["bid"], pb["ask"])
    kL = mid(kb["L"]["yes_bid"], kb["L"]["yes_ask"])
    kS = mid(kb["S"]["yes_bid"], kb["S"]["yes_ask"])
    if pm is None or kL is None or kS is None:
        return False, pm, kL
    ok = abs(pm - kL) <= MAX_MID_GAP and abs((1 - pm) - kS) <= MAX_MID_GAP
    ok = ok and abs(pm - kL) < abs(pm - (1 - kL)) - 0.02   # a swapped mapping near 50/50 cannot pass
    return ok, pm, kL


def evaluate(g, km, rb):
    """Rows for one game's books: (direction dict, flag bool)."""
    pb, kb = rb
    if pb["state"] not in (None, "MARKET_STATE_OPEN"):
        return [], None, None, False
    sane, pm, kmid = sanity(pb, kb)
    return directions(g, pb, kb), pm, kmid, sane


def scan(logdir, st, kcache):
    t0 = time.time()
    t = now()
    errs, pgs = [], []
    for name, pslug, kser, tie in LEAGUES:
        pgs += poly_games(pslug, name, tie, t, errs)
    if time.time() - kcache.get("_t", 0) > KALSHI_LIST_S:
        ne = []
        fresh = {name: kalshi_events(kser, ne) for name, _, kser, _ in LEAGUES}
        if not ne:
            kcache.clear()
            kcache.update(fresh)
            kcache["_t"] = time.time()
        else:
            errs += ne
            for k, v in fresh.items():
                if v or k not in kcache:
                    kcache[k] = v
    kev = {name: kcache.get(name, []) for name, _, _, _ in LEAGUES}
    matched, unmatched = [], 0
    for g in pgs:
        ke, km, sc = match_game(g, kev[g["league"]])
        key = g["slug"]
        if key not in st["seen"]:
            append(os.path.join(logdir, "matches.csv"), MATCH_F, {
                "first_seen_utc": iso(t), "league": g["league"], "poly_slug": key, "poly_long": g["L_name"],
                "poly_short": g["S_name"], "kalshi_event": ke["event"] if ke else "",
                "kalshi_long_mkt": km["L"]["ticker"] if km else "", "kalshi_short_mkt": km["S"]["ticker"] if km else "",
                "score": sc if ke else "", "status": "MATCHED" if ke else str(sc).upper()})
        st["seen"][key] = iso(t)
        if ke:
            if any(m["status"] not in ("active", "open") for m in km.values()):
                continue
            matched.append((crude_edge(g, km), g, ke, km))
        else:
            unmatched += 1
    matched.sort(key=lambda x: -x[0])
    todo = [x for x in matched if x[0] >= SCREEN_EDGE][:MAX_BOOKS]
    hist = {"evals": 0, "edge_ge_0": 0, "edge_ge_05c": 0, "edge_ge_1c": 0}
    flags = persist = trades = books = 0
    pending = []
    for _, g, ke, km in todo:
        rb, span, why = read_books(g, km)
        if rb is None:
            if why == "read_failed":
                errs.append("book %s" % g["slug"])
            elif why == "poly_cached":
                errs.append("cached %s" % g["slug"])
            continue
        books += 1
        dirs, pmid, kmid, sane = evaluate(g, km, rb)
        for d in dirs:
            h = d["h10"]
            ekey = "%s|%s" % (g["slug"], d["direction"])
            if h is None:
                continue
            hist["evals"] += 1
            hist["edge_ge_0"] += h["edge"] >= -EPS
            hist["edge_ge_05c"] += h["edge"] >= 0.005 - EPS
            hist["edge_ge_1c"] += h["edge"] >= 0.01 - EPS
            flag = h["edge"] >= FLAG_EDGE - EPS and sane
            if h["edge"] < FLAG_EDGE - EPS:
                st["open_gap"].pop(ekey, None)    # the gap is closed: a later gap is a new episode
            if h["edge"] >= NEAR_EDGE and st["near_rows"] < NEAR_CAP:
                st["near_rows"] += 1
                append(os.path.join(logdir, "near.csv"), NEAR_F, {
                    "utc": iso(now()), "league": g["league"], "poly_slug": g["slug"], "live": int(g["live"]),
                    "direction": d["direction"], "poly_leg": d["poly_leg"], "poly_px10": r4(h["pa"]),
                    "kalshi_leg": "%s %s" % (km[d["kteam"]]["ticker"], d["kside"]), "kalshi_px10": r4(h["ka"]),
                    "edge10": r4(h["edge"]), "edge10_rebate": r4(h["edge_r"]),
                    "best_size": d["best"]["c"] if d["best"] else "", "best_net": r4(d["best"]["net"]) if d["best"]
                    else "", "poly_mid": r4(pmid), "kalshi_mid": r4(kmid), "read_span_s": "%.2f" % span,
                    "flag": "FLAG" if flag else ("SUSPECT" if h["edge"] >= FLAG_EDGE - EPS else "")})
            if flag:
                flags += 1
                pending.append((now(), time.time(), g, ke, km, d, h, span, (rb[0].get("cache", ""), rb[0].get("tt", ""))))
    # confirm all flags together, 10 s after each was seen
    for ft, ft_s, g, ke, km, d, h, span, ptt in pending:
        time.sleep(max(0, CONFIRM_S - (time.time() - ft_s)))
        rb2, span2, why2 = read_books(g, km)
        c10 = best = None
        if rb2:
            dirs2, _, _, sane2 = evaluate(g, km, rb2)
            pb2, kb2 = rb2
            d2 = [x for x in directions(g, pb2, kb2, keep_all=True) if x["direction"] == d["direction"]
                  and x["kteam"] == d["kteam"] and x["kside"] == d["kside"]]
            if d2 and sane2:
                c10, best = d2[0]["h10"], d2[0]["best"]
        ok = c10 is not None and c10["edge"] >= FLAG_EDGE - EPS and best is not None
        ekey = "%s|%s" % (g["slug"], d["direction"])
        new_ep = ok and ekey not in st["open_gap"]
        if rb2 is None:
            reason = "confirm_" + why2
        elif not ok:
            reason = "gap_gone_or_insane"
        else:
            reason = "" if new_ep else "same_episode"
        if ok:
            persist += 1
            st["open_gap"][ekey] = iso(ft)
        append(os.path.join(logdir, "opps.csv"), OPP_F, {
            "utc": iso(ft), "league": g["league"], "poly_slug": g["slug"], "kalshi_event": ke["event"],
            "live": int(g["live"]), "direction": d["direction"], "poly_leg": d["poly_leg"],
            "kalshi_leg": "%s %s" % (km[d["kteam"]]["ticker"], d["kside"]), "edge10": r4(h["edge"]),
            "best_size": d["best"]["c"] if d["best"] else "", "read_span_s": "%.2f" % span,
            "confirm_utc": iso(now()), "confirm_edge10": r4(c10["edge"]) if c10 else "",
            "confirm_span_s": "%.2f" % span2, "persist": int(ok), "trade": int(new_ep), "reason": reason,
            "poly_cache": ptt[0], "poly_tt": ptt[1], "confirm_poly_tt": rb2[0].get("tt", "") if rb2 else ""})
        if new_ep:
            trades += 1
            append(os.path.join(logdir, "trades.csv"), TRADE_F, {
                "utc": iso(ft), "league": g["league"], "poly_slug": g["slug"], "kalshi_event": ke["event"],
                "live": int(g["live"]), "direction": d["direction"], "poly_leg": d["poly_leg"],
                "kalshi_ticker": km[d["kteam"]]["ticker"], "kalshi_side": d["kside"], "contracts": best["c"],
                "poly_avg": r4(best["pa"]), "kalshi_avg": r4(best["ka"]), "poly_fee": "%.2f" % best["pf"],
                "kalshi_fee": "%.2f" % best["kf"], "cost": "%.4f" % best["cost"],
                "net_expected": "%.4f" % best["net"], "net_expected_rebate": "%.4f" % (best["edge_r"] * best["c"]),
                "game_start_utc": iso(g["start"]), "status": "OPEN", "poly_tt": ptt[1],
                "confirm_poly_tt": rb2[0].get("tt", "") if rb2 else ""})
    status = "OK" if not errs else ("PARTIAL" if pgs else "ERROR")
    row = {"scan_utc": iso(t), "status": status, "secs": "%.1f" % (time.time() - t0), "poly_games": len(pgs),
           "kalshi_events": sum(len(v) for v in kev.values()), "matched": len(matched), "unmatched": unmatched,
           "books_read": books, "errors": len(errs), "flags": flags, "persist": persist, "trades": trades,
           "version": VERSION}
    row.update(hist)
    append(os.path.join(logdir, "scans.csv"), SCAN_F, row)
    if errs:
        sys.stderr.write("%s errors: %s\n" % (iso(t), "; ".join(errs[:5])))
    return row


def run_hook(hook):
    if os.path.exists(hook):
        try:
            subprocess.run(["bash", hook], timeout=120)
        except Exception as e:
            sys.stderr.write("hook error: %r\n" % e)


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        sys.exit(2)
    logdir = a[0]
    minutes = float(a[a.index("--minutes") + 1]) if "--minutes" in a else 345
    interval = float(a[a.index("--interval") + 1]) if "--interval" in a else 60
    once = "--once" in a
    os.makedirs(logdir, exist_ok=True)
    hook = os.path.join(os.path.dirname(os.path.abspath(logdir)), "commit.sh")
    st = load_state(logdir)
    kcache = {}
    end = time.time() + minutes * 60
    n = 0
    while True:
        t_scan = time.time()
        if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "HALT")):
            print("HALT file present, stopping")
            break
        try:
            row = scan(logdir, st, kcache)
            print("%s %s games=%s matched=%s books=%s evals=%s >=1c=%s flags=%s persist=%s trades=%s %ss" % (
                row["scan_utc"], row["status"], row["poly_games"], row["matched"], row["books_read"], row["evals"],
                row["edge_ge_1c"], row["flags"], row["persist"], row["trades"], row["secs"]), flush=True)
        except Exception as e:  # never die on one bad scan
            append(os.path.join(logdir, "scans.csv"), SCAN_F, {"scan_utc": iso(now()), "status": "ERROR",
                                                                "version": VERSION})
            sys.stderr.write("scan error: %r\n" % e)
        try:
            save_state(logdir, st)
            n += 1
            if n % 10 == 1:
                settle(logdir)
            summary(logdir)
        except Exception as e:
            sys.stderr.write("state/settle error: %r\n" % e)
        if n % 5 == 0:
            run_hook(hook)
        if once or time.time() + interval > end:
            break
        time.sleep(max(0, interval - (time.time() - t_scan)))
    try:
        settle(logdir)
        summary(logdir)
    except Exception as e:
        sys.stderr.write("final settle error: %r\n" % e)
    run_hook(hook)


if __name__ == "__main__":
    main()
