#!/usr/bin/env python3
"""SENTINEL HR8 paper logger (project docs 170b, 171). PAPER ONLY: public data, no key, no account, no order.

Every 15-minute round, 8 minutes before the close, for the nine Kalshi coin series it logs:
  the Kalshi order book (best bid/ask and sizes), the round's target (floor_strike), the coin's Coinbase price now,
  the Coinbase price at the round's start, and the coin's recent one-minute volatility.
From these it computes a simple model probability that the coin ends at or above the target, and logs two paper lines:
  BASE  : buy the side asked 0.70 to 0.80 (replicates the back-test of doc 170b on live quotes)
  MODEL : buy a side when the model gives it 0.70 or more AND at least 5 points more than its ask (ask 0.50 to 0.95)
Later runs fill in each market's result. Usage: python3 hr8_paper.py LOGDIR [--minutes N] [--once]
"""
import csv, datetime as dt, json, math, os, statistics, subprocess, sys, time, urllib.request

VERSION = "hr8-1.0"
B = "https://api.elections.kalshi.com/trade-api/v2"
CB = "https://api.exchange.coinbase.com"
COINS = {"KXBTC15M": "BTC", "KXETH15M": "ETH", "KXSOL15M": "SOL", "KXXRP15M": "XRP", "KXDOGE15M": "DOGE",
         "KXBNB15M": "BNB", "KXHYPE15M": "HYPE", "KXZEC15M": "ZEC", "KXNEAR15M": "NEAR"}
LEAD = 480            # log 8 minutes before the close
WAIT = 3              # read 3 s after the decision time
LATE_OK = 60          # a round read more than 60 s late is marked LATE and makes no paper bet
HORIZON_MIN = 7.5     # the result is a 60-second average ending at the close, so about 7.5 minutes of movement remain
EDGE = 0.05
U = dt.timezone.utc
OBS_F = ["slot_close_utc", "read_utc", "lag_s", "status", "series", "ticker", "strike", "yes_bid", "yes_bid_size",
         "yes_ask", "yes_ask_size", "cb_now", "cb_bid", "cb_ask", "cb_at_open", "sig_1m_15", "sig_1m_60",
         "z_strike", "p_yes_strike", "z_cb", "p_yes_cb", "base_side", "base_ask", "model_side", "model_ask",
         "model_p", "result", "version"]


def now():
    return dt.datetime.now(U)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def get(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "sentinel-hr8-paper", "Accept": "application/json"})
            return json.load(urllib.request.urlopen(req, timeout=12))
        except Exception as e:
            if i == tries - 1:
                return {"_err": str(e)[:120]}
            time.sleep(0.6 * (i + 1))


def f(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def phi(z):
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def sigma_1m(closes):
    """Standard deviation of one-minute log returns. closes: oldest first. None if fewer than 6 returns."""
    r = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a and b and a > 0 and b > 0]
    if len(r) < 6:
        return None
    s = statistics.pstdev(r)
    return s if s > 0 else None


def model_p(ref, spot, sig):
    """P(coin ends at or above ref) with no drift: Phi(ln(spot/ref) / (sig * sqrt(minutes left)))."""
    if not ref or not spot or not sig or ref <= 0 or spot <= 0 or sig <= 0:
        return None, None
    z = math.log(spot / ref) / (sig * math.sqrt(HORIZON_MIN))
    return z, phi(z)


def book_top(ob):
    b = (ob or {}).get("orderbook_fp") or (ob or {}).get("orderbook") or {}
    yl, nl = b.get("yes_dollars") or [], b.get("no_dollars") or []
    yb, ybs = (f(yl[-1][0]), f(yl[-1][1])) if yl else (None, None)
    ya, yas = (round(1 - f(nl[-1][0]), 4), f(nl[-1][1])) if nl and f(nl[-1][0]) is not None else (None, None)
    return yb, ybs, ya, yas


def base_pick(yb, ya):
    """Side asked 0.70 to under 0.80, exactly one side, spread at most 3c (as in doc 170a)."""
    if yb is None or ya is None or yb <= 0 or ya <= 0 or round(ya - yb, 4) > 0.03:
        return "", None
    na = round(1 - yb, 4)
    yin, nin = 0.70 <= ya < 0.80, 0.70 <= na < 0.80
    if yin == nin:
        return "", None
    return ("yes", ya) if yin else ("no", na)


def model_pick(yb, ya, p_yes):
    """A side whose model probability is 0.70 or more and at least EDGE above its ask; ask 0.50 to 0.95; spread <= 3c."""
    if p_yes is None or yb is None or ya is None or yb <= 0 or ya <= 0 or round(ya - yb, 4) > 0.03:
        return "", None, None
    for side, ask, p in (("yes", ya, p_yes), ("no", round(1 - yb, 4), 1 - p_yes)):
        if p >= 0.70 and 0.50 <= ask <= 0.95 and p - ask >= EDGE - 1e-9:
            return side, ask, p
    return "", None, None


def read_csv(p):
    if not os.path.exists(p):
        return []
    with open(p, newline="") as fh:
        return list(csv.DictReader(fh))


def write_csv(p, fields, rows):
    tmp = p + ".tmp"
    with open(tmp, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, p)


def cb_data(coin, open_t):
    """Coinbase: mid now, and one-minute closes (oldest first) with the close of the minute ending at the round start."""
    tk = get(f"{CB}/products/{coin}-USD/ticker")
    bid, ask = f(tk.get("bid")), f(tk.get("ask"))
    mid = (bid + ask) / 2 if bid and ask else f(tk.get("price"))
    cd = get(f"{CB}/products/{coin}-USD/candles?granularity=60")
    rows = sorted([r for r in cd if isinstance(r, list) and len(r) >= 5], key=lambda r: r[0]) if isinstance(cd, list) else []
    closes = [f(r[4]) for r in rows]
    at_open = None
    o = int(open_t.timestamp())
    for r in rows:
        if r[0] == o - 60:          # the candle that starts one minute before the round opens
            at_open = f(r[4])
    return mid, bid, ask, at_open, sigma_1m(closes[-16:]), sigma_1m(closes[-61:])


def run_slot(close_t, logdir):
    target = close_t - dt.timedelta(seconds=LEAD - WAIT)
    while now() < target:
        time.sleep(min(5, max(0.2, (target - now()).total_seconds())))
    lag = (now() - (close_t - dt.timedelta(seconds=LEAD))).total_seconds()
    status = "OK" if lag <= LATE_OK else "LATE"
    open_t = close_t - dt.timedelta(minutes=15)
    rows = []
    for series, coin in COINS.items():
        j = get(f"{B}/markets?series_ticker={series}&status=open&limit=20")
        m = next((x for x in (j.get("markets") or []) if x.get("close_time") == iso(close_t)), None)
        if not m:
            rows.append({"slot_close_utc": iso(close_t), "read_utc": iso(now()), "lag_s": round(lag, 1),
                         "status": "NO_MARKET", "series": series, "version": VERSION})
            continue
        yb, ybs, ya, yas = book_top(get(f"{B}/markets/{m['ticker']}/orderbook?depth=1"))
        strike = f(m.get("floor_strike"))
        mid, cbb, cba, at_open, s15, s60 = cb_data(coin, open_t)
        zs, ps = model_p(strike, mid, s15)
        zc, pc = model_p(at_open, mid, s15)
        bs, ba = base_pick(yb, ya) if status == "OK" else ("", None)
        ms, ma, mp = model_pick(yb, ya, pc) if status == "OK" else ("", None, None)
        r4 = lambda v, n=4: "" if v is None else round(v, n)
        rows.append({"slot_close_utc": iso(close_t), "read_utc": iso(now()), "lag_s": round(lag, 1), "status": status,
                     "series": series, "ticker": m["ticker"], "strike": r4(strike, 8), "yes_bid": r4(yb),
                     "yes_bid_size": r4(ybs, 2), "yes_ask": r4(ya), "yes_ask_size": r4(yas, 2), "cb_now": r4(mid, 8),
                     "cb_bid": r4(cbb, 8), "cb_ask": r4(cba, 8), "cb_at_open": r4(at_open, 8), "sig_1m_15": r4(s15, 7),
                     "sig_1m_60": r4(s60, 7), "z_strike": r4(zs, 3), "p_yes_strike": r4(ps), "z_cb": r4(zc, 3),
                     "p_yes_cb": r4(pc), "base_side": bs, "base_ask": r4(ba), "model_side": ms, "model_ask": r4(ma),
                     "model_p": r4(mp), "result": "", "version": VERSION})
    p = os.path.join(logdir, "obs.csv")
    write_csv(p, OBS_F, read_csv(p) + rows)
    return rows


def settle(logdir):
    p = os.path.join(logdir, "obs.csv")
    rows = read_csv(p)
    cutoff = iso(now() - dt.timedelta(minutes=3))
    todo = [r for r in rows if r.get("ticker") and not r.get("result") and r["slot_close_utc"] < cutoff]
    n = 0
    for r in todo[:60]:
        j = get(f"{B}/markets/{r['ticker']}", tries=2)
        res = ((j.get("market") or {}).get("result") or "")
        if res in ("yes", "no"):
            r["result"] = res
            n += 1
    if n:
        write_csv(p, OBS_F, rows)
    return n


def line_stats(rows, side_key, ask_key):
    b = [r for r in rows if r.get(side_key) and r.get("result") in ("yes", "no") and f(r.get(ask_key))]
    tot = cost = wins = 0.0
    for r in b:
        a = f(r[ask_key]); fee = 0.07 * a * (1 - a); w = r["result"] == r[side_key]
        tot += (1 - a - fee) if w else (-a - fee); cost += a + fee; wins += w
    return {"bets": len(b), "wins": int(wins), "net": round(tot, 4), "cost": round(cost, 4),
            "per_dollar_pct": round(100 * tot / cost, 3) if cost else None,
            "days": len({r["slot_close_utc"][:10] for r in b})}


def summarize(logdir):
    rows = read_csv(os.path.join(logdir, "obs.csv"))
    ok = [r for r in rows if r.get("status") == "OK"]
    s = {"version": VERSION, "updated_utc": iso(now()), "rows": len(rows), "ok_rows": len(ok),
         "slots": len({r["slot_close_utc"] for r in rows}), "first": rows[0]["slot_close_utc"] if rows else None,
         "BASE": line_stats(ok, "base_side", "base_ask"), "MODEL": line_stats(ok, "model_side", "model_ask")}
    with open(os.path.join(logdir, "summary.json"), "w") as fh:
        json.dump(s, fh, indent=1)
    return s


def next_close(t):
    """The first quarter-hour close whose decision time (close - LEAD) is still at least 10 s ahead."""
    c = t.replace(minute=t.minute // 15 * 15, second=0, microsecond=0)
    while c - dt.timedelta(seconds=LEAD) < t + dt.timedelta(seconds=10):
        c += dt.timedelta(minutes=15)
    return c


def main():
    logdir = sys.argv[1]
    os.makedirs(logdir, exist_ok=True)
    minutes = int(sys.argv[sys.argv.index("--minutes") + 1]) if "--minutes" in sys.argv else 345
    once = "--once" in sys.argv
    end = now() + dt.timedelta(minutes=minutes)
    hook = os.path.join(os.path.dirname(os.path.abspath(logdir)), "commit.sh")
    while True:
        c = next_close(now())
        if not once and c - dt.timedelta(seconds=LEAD) > end:
            break
        try:
            run_slot(c, logdir)
            settle(logdir)
            summarize(logdir)
        except Exception as e:           # a bad round must not stop the logger
            print("slot error", iso(c), repr(e)[:200], flush=True)
        if os.path.exists(hook):
            subprocess.run(["bash", hook], timeout=120, check=False)
        if once:
            break
    try:
        settle(logdir); summarize(logdir)
    except Exception:
        pass


if __name__ == "__main__":
    main()
