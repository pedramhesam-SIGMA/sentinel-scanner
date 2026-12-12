#!/usr/bin/env python3
"""SENTINEL F3 paper logger. READ-ONLY: public Kalshi market data, no key, no orders, no account.

Frozen rule F3 (research_b FROZEN.md, frozen 2026-12-10T17:08:53Z; confirm.py: k=7, lo=0.95, hi=0.995, N=3, X=0.80,
mode "l", group CMDTY):
  Series: the 8 commodity 15-minute series below. At 7 minutes (420 s) before each close (skip Thursday 3 to 5 AM ET):
  - on the LIVE order book, exactly one side's ask is 0.95 to 0.995 (YES ask = yes ask; NO ask = 1 - yes bid)
    and the yes spread is 3c or less;
  - path filter: the favoured side's LOWEST price inside each of the 3 one-minute candles ending at close-420,
    close-480 and close-540 was 0.80 or higher (YES favoured: yes_bid low; NO favoured: 1 - yes_ask high;
    a candle with no yes_bid close is skipped, as in research lib.fav_path);
  - log a paper buy of 10 contracts at the displayed ask, only if the displayed size at that ask is at least 10.
  Hold to settlement. Taker fee ceil(0.07 x 10 x P x (1-P)) cents.
Diagnostics: the same book decision WITHOUT the path filter is logged to bets_nofilter.csv, so the summary can show
what the filter removes.

Usage: python3 f3_paper.py LOGDIR [--minutes N] [--series A,B,...]
  Runs slot after slot until N minutes have passed (default 345), then exits. Each slot appends to:
    LOGDIR/slots.csv          one row per 15-minute slot (coverage)
    LOGDIR/obs.csv            one row per market seen at the decision time (book, path low, both decisions)
    LOGDIR/bets.csv           one row per F3 paper bet; result and net filled in after settlement
    LOGDIR/bets_nofilter.csv  one row per paper bet of the same rule without the path filter (diagnostic)
    LOGDIR/summary.json       running totals and the pass bar
  --series replaces the series list (smoke tests only, for example on 24/7 crypto series on a weekend);
  rows are then marked group SMOKE and version f3-x-smoke, and must never be counted as F3 evidence.
  After each slot the optional hook LOGDIR/../commit.sh is run (used by the GitHub workflow to push the log).
"""
import csv, datetime as dt, json, math, os, random, subprocess, sys, time, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

VERSION = "f3-1.0"
B = "https://api.elections.kalshi.com/trade-api/v2"
CMDTY = ["KXGOLD15M", "KXSILVER15M", "KXPLATINUM15M", "KXPALLADIUM15M", "KXCOPPER15M", "KXWTI15M", "KXBRENT15M",
         "KXNATGAS15M"]
SERIES = [(s, "CMDTY") for s in CMDTY]
LO, HI, MAXSPREAD, MINSIZE, N = 0.95, 0.995, 0.03, 10.0, 10
LEAD = 420          # decide 7 minutes before close
PATH_N, PATH_MIN = 3, 0.80   # 3 one-minute candles ending at the decision time; favoured intrabar low >= 0.80
PREFETCH = 45       # list this slot's markets 45 s before the decision time
CANDLE_WAIT = 3     # candles publish about 1 s after the minute ends; read candles and books 3 s after decision
LATE_OK = 60        # a slot whose reads start more than 60 s after the decision time is logged LATE, no bets
SLIP = 0.005        # pass-bar stress: 0.5c added to every ask
EPS = 1e-9
ET = ZoneInfo("America/New_York")

SLOT_F = ["slot_close_utc", "decision_utc", "status", "lag_s", "series_ok", "series_err", "candle_err",
          "late_quotes", "markets", "bets", "bets_nofilter", "version"]
OBS_F = ["slot_close_utc", "quote_utc", "secs_to_close", "group", "series", "ticker", "yes_bid", "yes_ask",
         "yes_bid_size", "yes_ask_size", "list_yes_bid", "list_yes_ask", "volume", "decision", "side",
         "path_low", "path_candles", "f3_decision"]
BET_F = ["slot_close_utc", "quote_utc", "secs_to_close", "group", "series", "ticker", "side", "ask", "size_at_ask",
         "spread", "path_low", "contracts", "fee", "cost", "result", "net", "settled_utc"]


def now():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def get(path, params=None, tries=6):
    url = B + path + ("?" + urllib.parse.urlencode(params) if params else "")
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "sentinel-f3-paper"})
            return json.load(urllib.request.urlopen(req, timeout=15))
        except Exception as e:  # HTTP 429 and network errors: retry with backoff
            if i == tries - 1:
                return {"_err": str(e)[:120]}
            time.sleep(min(8, 0.7 * 2 ** i) + random.random() * 0.3)


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def fee(n, a):
    return math.ceil(0.07 * n * a * (1 - a) * 100 - EPS) / 100.0


def inband(a):
    return a is not None and LO - EPS <= a <= HI + EPS


def decide(yb, ya, ybs, yas):
    """Return (decision, side, ask, size) for one live book quote. Pure function, unit-tested.
    Same logic as P15-1 with the F3 band."""
    if yb is None or ya is None or yb <= 0 or ya <= 0 or ya >= 1 or yb >= 1:
        return "no_quote", None, None, None
    if yb >= ya - EPS:
        return "crossed", None, None, None
    ay, an = round(ya, 4), round(1 - yb, 4)
    iy, inn = inband(ay), inband(an)
    if not iy and not inn:
        return "out_of_band", None, None, None
    if iy and inn:
        return "both_in_band", None, None, None
    if ya - yb > MAXSPREAD + EPS:
        return "wide_spread", None, None, None
    side, ask, size = ("yes", ay, yas) if iy else ("no", an, ybs)
    if size is None or size < MINSIZE - EPS:
        return "thin", side, ask, size
    return "bet", side, ask, size


def path_low(candles, close_ts, side):
    """Research lib.fav_path(m, k=7, N=3, side, mode='l'): min over the candles ending close-420, close-480,
    close-540 of the favoured side's intrabar extreme (YES: yes_bid low; NO: 1 - yes_ask high).
    A missing candle, or one with no yes_bid close, is skipped. Returns (min or None, candles used)."""
    by_end = {c.get("end_period_ts"): c for c in candles or []}
    vals = []
    for j in range(PATH_N):
        c = by_end.get(close_ts - LEAD - 60 * j)
        if not c:
            continue
        yb, ya = c.get("yes_bid") or {}, c.get("yes_ask") or {}
        if f(yb.get("close_dollars")) is None:
            continue
        v = f(yb.get("low_dollars")) if side == "yes" else f(ya.get("high_dollars"))
        if v is None:
            continue
        vals.append(v if side == "yes" else round(1 - v, 4))
    return (min(vals) if vals else None), len(vals)


def f3_decide(d, pl):
    """Apply the path filter to a book decision. 'bet' only if the book says bet and path low >= 0.80."""
    if d != "bet":
        return d
    if pl is None:
        return "no_path"
    if pl < PATH_MIN - EPS:
        return "path_fail"
    return "bet"


def is_maint(decision_t):
    e = decision_t.astimezone(ET)
    return e.weekday() == 3 and 3 <= e.hour < 5


def read_csv(p):
    try:
        with open(p, newline="") as fh:
            return list(csv.DictReader(fh))
    except FileNotFoundError:
        return []


def write_csv(p, fields, rows):
    tmp = p + ".tmp"
    with open(tmp, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})
    os.replace(tmp, p)


def append_csv(p, fields, rows):
    new = not os.path.exists(p)
    with open(p, "a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        if new:
            w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


def sleep_until(t):
    w = (t - now()).total_seconds()
    if w > 0:
        time.sleep(w)


def fetch_candles(tickers, close_ts):
    """One batch of 1-minute candles for all markets of the slot. Retries (up to 3 times, 2 s apart) while any
    market is missing the candle that ends at the decision time (it publishes about 1 s after the minute)."""
    path, err = {}, 0
    for attempt in range(4):
        for i in range(0, len(tickers), 50):
            grp = tickers[i:i + 50]
            j = get("/markets/candlesticks", {"market_tickers": ",".join(grp),
                                              "start_ts": close_ts - LEAD - 60 * PATH_N - 60,
                                              "end_ts": close_ts - LEAD, "period_interval": 1}, tries=3)
            if "_err" in j:
                err += 1
                continue
            for x in j.get("markets") or []:
                path[x.get("market_ticker")] = x.get("candlesticks") or []
        missing = [t for t in tickers
                   if not any(c.get("end_period_ts") == close_ts - LEAD for c in path.get(t, []))]
        if not missing or attempt == 3:
            return path, err
        time.sleep(2)
    return path, err


def run_slot(close_t, logdir, series=SERIES, version=VERSION):
    decision_t = close_t - dt.timedelta(seconds=LEAD)
    close_ts = int(close_t.timestamp())
    slot = {"slot_close_utc": iso(close_t), "decision_utc": iso(decision_t), "version": version,
            "series_ok": 0, "series_err": 0, "candle_err": 0, "late_quotes": 0, "markets": 0, "bets": 0,
            "bets_nofilter": 0}
    if is_maint(decision_t):
        slot.update(status="SKIP_MAINT", lag_s="")
        append_csv(os.path.join(logdir, "slots.csv"), SLOT_F, [slot])
        return slot
    # Step 1: find the markets closing at this slot, shortly before the decision time (they open 15 min before
    # close). The list's own quotes can be stale by many seconds, so they are logged for reference only.
    sleep_until(decision_t - dt.timedelta(seconds=PREFETCH))
    cands = []
    for s, g in series:
        if (now() - decision_t).total_seconds() > LATE_OK:
            slot["series_err"] += 1
            continue
        j = get("/markets", {"series_ticker": s, "status": "open", "limit": 50}, tries=3)
        if "_err" in j:
            slot["series_err"] += 1
            continue
        slot["series_ok"] += 1
        for m in j.get("markets") or []:
            if m.get("close_time") == iso(close_t):
                cands.append((s, g, m))
        time.sleep(0.12)
    # Step 2: at the decision time (+3 s for the last candle to publish) read the path candles, then the books.
    sleep_until(decision_t + dt.timedelta(seconds=CANDLE_WAIT))
    lag = (now() - decision_t).total_seconds()
    slot["lag_s"] = round(lag, 1)
    if lag > LATE_OK:
        slot["status"] = "LATE"
        append_csv(os.path.join(logdir, "slots.csv"), SLOT_F, [slot])
        return slot
    path, slot["candle_err"] = fetch_candles([m.get("ticker") for _, _, m in cands], close_ts) if cands else ({}, 0)
    seen = {r["ticker"] for r in read_csv(os.path.join(logdir, "bets.csv"))}
    seen_nf = {r["ticker"] for r in read_csv(os.path.join(logdir, "bets_nofilter.csv"))}
    obs, bets, bets_nf = [], [], []
    # Book levels are bids; YES ask = 1 - best NO bid (size = NO bid size); NO ask = 1 - best YES bid.
    for s, g, m in cands:
        tk = m.get("ticker")
        if (now() - decision_t).total_seconds() > LATE_OK:
            slot["late_quotes"] += 1
            obs.append({"slot_close_utc": iso(close_t), "group": g, "series": s, "ticker": tk, "decision": "late"})
            continue
        ob = get(f"/markets/{tk}/orderbook", {"depth": 1}, tries=3)
        qt = now()
        if "_err" in ob:
            obs.append({"slot_close_utc": iso(close_t), "quote_utc": iso(qt), "group": g, "series": s,
                        "ticker": tk, "decision": "book_error"})
            continue
        b = ob.get("orderbook_fp") or {}
        yl, nl = b.get("yes_dollars") or [], b.get("no_dollars") or []
        yb, ybs = (f(yl[-1][0]), f(yl[-1][1])) if yl else (None, None)
        ya, yas = (round(1 - f(nl[-1][0]), 4), f(nl[-1][1])) if nl else (None, None)
        d, side, ask, size = decide(yb, ya, ybs, yas)
        pl, pn = path_low(path.get(tk), close_ts, side) if side else (None, "")
        fd = f3_decide(d, pl) if tk in path or d != "bet" else "no_candles"
        secs = round((close_t - qt).total_seconds(), 1)
        obs.append({"slot_close_utc": iso(close_t), "quote_utc": iso(qt), "secs_to_close": secs, "group": g,
                    "series": s, "ticker": tk, "yes_bid": yb, "yes_ask": ya, "yes_bid_size": ybs,
                    "yes_ask_size": yas, "list_yes_bid": f(m.get("yes_bid_dollars")),
                    "list_yes_ask": f(m.get("yes_ask_dollars")), "volume": m.get("volume_fp"), "decision": d,
                    "side": side or "", "path_low": "" if pl is None else pl, "path_candles": pn,
                    "f3_decision": fd})
        if d == "bet" and secs >= LEAD - LATE_OK:
            fe = fee(N, ask)
            row = {"slot_close_utc": iso(close_t), "quote_utc": iso(qt), "secs_to_close": secs, "group": g,
                   "series": s, "ticker": tk, "side": side, "ask": f"{ask:.4f}", "size_at_ask": size,
                   "spread": round(ya - yb, 4), "path_low": "" if pl is None else pl, "contracts": N,
                   "fee": f"{fe:.2f}", "cost": f"{N * ask + fe:.4f}", "result": "", "net": "", "settled_utc": ""}
            if tk not in seen_nf:
                bets_nf.append(dict(row)); seen_nf.add(tk)
            if fd == "bet" and tk not in seen:
                bets.append(dict(row)); seen.add(tk)
        time.sleep(0.12)
    slot["markets"], slot["bets"], slot["bets_nofilter"] = len(obs), len(bets), len(bets_nf)
    if slot["series_ok"] == 0:
        slot["status"] = "ERROR"
    elif slot["series_err"] or slot["late_quotes"] or slot["candle_err"]:
        slot["status"] = "PARTIAL"
    else:
        slot["status"] = "OK"
    append_csv(os.path.join(logdir, "obs.csv"), OBS_F, obs)
    append_csv(os.path.join(logdir, "bets.csv"), BET_F, bets)
    append_csv(os.path.join(logdir, "bets_nofilter.csv"), BET_F, bets_nf)
    append_csv(os.path.join(logdir, "slots.csv"), SLOT_F, [slot])
    return slot


def settle_file(p):
    rows = read_csv(p)
    pend = [r for r in rows if not r.get("result")]
    if not pend:
        return
    t = now()
    by = {}
    for r in pend:
        by.setdefault(r["series"], []).append(r)
    changed = False
    for s, rs in by.items():
        ct = [dt.datetime.fromisoformat(r["slot_close_utc"].replace("Z", "+00:00")) for r in rs]
        if min(ct) > t - dt.timedelta(minutes=2):
            continue
        res, cursor = {}, None
        for _ in range(10):
            prm = {"series_ticker": s, "min_close_ts": int(min(ct).timestamp()) - 60,
                   "max_close_ts": int(max(ct).timestamp()) + 60, "limit": 1000}
            if cursor:
                prm["cursor"] = cursor
            j = get("/markets", prm)
            if "_err" in j:
                break
            for m in j.get("markets") or []:
                res[m.get("ticker")] = m.get("result")
            cursor = j.get("cursor")
            if not cursor:
                break
        for r in rs:
            out = res.get(r["ticker"])
            if out not in ("yes", "no") and dt.datetime.fromisoformat(r["slot_close_utc"].replace("Z", "+00:00")) < t - dt.timedelta(days=2):
                r["result"] = "unsettled"; r["settled_utc"] = iso(t); changed = True
                continue
            if out in ("yes", "no"):
                win = out == r["side"]
                r["result"] = "win" if win else "loss"
                r["net"] = f"{(N if win else 0) - float(r['cost']):.4f}"
                r["settled_utc"] = iso(t)
                changed = True
        time.sleep(0.15)
    if changed:
        write_csv(p, BET_F, rows)


def settle(logdir):
    for name in ("bets.csv", "bets_nofilter.csv"):
        settle_file(os.path.join(logdir, name))


def boot_lb(daily, reps=5000, seed=7):
    """Day-block bootstrap: 2.5th percentile of mean return per dollar, resampling whole UTC days."""
    if len(daily) < 2:
        return None
    rnd = random.Random(seed)
    vals = []
    for _ in range(reps):
        smp = [daily[rnd.randrange(len(daily))] for _ in daily]
        st = sum(x[1] for x in smp)
        vals.append(sum(x[0] for x in smp) / st if st else 0)
    vals.sort()
    return vals[int(0.025 * reps)]


def slip_net(r, slip=SLIP):
    """Net and cost of one settled bet if the ask had been `slip` higher (fee recomputed), as research lib.bet."""
    a = min(round(float(r["ask"]) + slip, 4), 0.999)
    cost = N * a + fee(N, a)
    return ((N - cost) if r["result"] == "win" else -cost), cost


def stats(done):
    staked = sum(float(r["cost"]) for r in done)
    net = sum(float(r["net"]) for r in done)
    sn = [slip_net(r) for r in done]
    s_net, s_st = sum(x[0] for x in sn), sum(x[1] for x in sn)
    days = {}
    for r in done:
        d = days.setdefault(r["slot_close_utc"][:10], [0.0, 0.0, 0, 0])
        d[0] += float(r["net"]); d[1] += float(r["cost"]); d[2] += 1; d[3] += r["result"] == "loss"
    lb = boot_lb([(v[0], v[1]) for v in days.values()])
    return {"bets_settled": len(done), "losses": sum(r["result"] == "loss" for r in done),
            "staked": round(staked, 2), "net": round(net, 2),
            "ret_per_dollar_pct": round(100 * net / staked, 3) if staked else None,
            "boot95_lower_pct": round(100 * lb, 3) if lb is not None else None,
            "ret_per_dollar_plus_half_cent_pct": round(100 * s_net / s_st, 3) if s_st else None,
            "worst_day_net": round(min((v[0] for v in days.values()), default=0.0), 2),
            "days_with_bets": len(days)}, days, lb, (s_net, s_st)


def summarize(logdir):
    bets = read_csv(os.path.join(logdir, "bets.csv"))
    nf = read_csv(os.path.join(logdir, "bets_nofilter.csv"))
    slots = read_csv(os.path.join(logdir, "slots.csv"))
    done = [r for r in bets if r.get("result") in ("win", "loss")]
    nf_done = [r for r in nf if r.get("result") in ("win", "loss")]
    main_s, days, lb, (s_net, s_st) = stats(done)
    grp = {}
    for r in done:
        x = grp.setdefault(r["series"], {"bets": 0, "losses": 0, "net": 0.0, "staked": 0.0})
        x["bets"] += 1; x["losses"] += r["result"] == "loss"; x["net"] += float(r["net"]); x["staked"] += float(r["cost"])
    for x in grp.values():
        x["ret_per_dollar_pct"] = round(100 * x["net"] / x["staked"], 3) if x["staked"] else None
        x["net"] = round(x["net"], 2); x["staked"] = round(x["staked"], 2)
    st = {}
    for s in slots:
        st[s["status"]] = st.get(s["status"], 0) + 1
    first = min((r["slot_close_utc"] for r in bets), default=None)
    span_days = ((now() - dt.datetime.fromisoformat(first.replace("Z", "+00:00"))).total_seconds() / 86400
                 if first else 0)
    f3_tk = {r["ticker"] for r in bets}
    removed = [r for r in nf_done if r["ticker"] not in f3_tk]
    nf_s = stats(nf_done)[0]
    out = {"version": VERSION, "updated_utc": iso(now()),
           "rule": "F3, research_b FROZEN.md 2026-12-10T17:08:53Z; paper only",
           "bets_logged": len(bets)}
    out.update(main_s)
    out.update({
        "span_days": round(span_days, 1),
        "bets_per_day": round(len(done) / span_days, 1) if span_days >= 1 else None,
        "by_series": grp, "slot_status_counts": st,
        "daily": {k: {"net": round(v[0], 2), "bets": v[2], "losses": v[3]} for k, v in sorted(days.items())},
        "diagnostic_no_path_filter": {
            "bets_logged": len(nf), **nf_s,
            "removed_by_filter": {"bets_settled": len(removed),
                                  "losses": sum(r["result"] == "loss" for r in removed),
                                  "net": round(sum(float(r["net"]) for r in removed), 2)},
        },
        "pass_bar": {
            "bets_at_least_300": len(done) >= 300,
            "span_at_least_14_days": span_days >= 14,
            "ret_above_0.3pct": bool(main_s["staked"]) and 100 * main_s["net"] / main_s["staked"] > 0.3,
            "boot95_lower_above_0": lb is not None and lb > 0,
            "ret_positive_with_half_cent_added": bool(s_st) and s_net > 0,
            "worst_day_better_than_minus_40": main_s["worst_day_net"] > -40,
            "fee_type": "quadratic (taker only), multiplier 1, as in P15-1",
        },
    })
    out["pass_bar"]["ALL_PASS"] = all(v for k, v in out["pass_bar"].items() if k != "fee_type")
    with open(os.path.join(logdir, "summary.json"), "w") as fh:
        json.dump(out, fh, indent=1)
    return out


def hook(logdir):
    h = os.path.join(os.path.dirname(os.path.abspath(logdir)), "commit.sh")
    if os.path.exists(h):
        subprocess.run(["bash", h], timeout=120)


def main():
    logdir = sys.argv[1]
    minutes = int(sys.argv[sys.argv.index("--minutes") + 1]) if "--minutes" in sys.argv else 345
    series, version = SERIES, VERSION
    if "--series" in sys.argv:   # smoke tests only; never F3 evidence
        series = [(s, "SMOKE") for s in sys.argv[sys.argv.index("--series") + 1].split(",") if s]
        version = VERSION + "-smoke"
    os.makedirs(logdir, exist_ok=True)
    stop = now() + dt.timedelta(minutes=minutes)
    done = {r["slot_close_utc"] for r in read_csv(os.path.join(logdir, "slots.csv"))}  # never repeat a slot
    started = False
    while True:
        t = now()
        nxt = dt.datetime.fromtimestamp((int(t.timestamp()) // 900 + 1) * 900, dt.timezone.utc)
        if (nxt - t).total_seconds() < LEAD - LATE_OK:   # this slot's decision time is already past
            if iso(nxt) not in done and started:
                append_csv(os.path.join(logdir, "slots.csv"), SLOT_F, [{"slot_close_utc": iso(nxt), "status": "MISSED",
                           "version": version}])
                done.add(iso(nxt))
            nxt += dt.timedelta(minutes=15)
        while iso(nxt) in done:
            nxt += dt.timedelta(minutes=15)
        if nxt - dt.timedelta(seconds=LEAD) > stop:
            break
        started = True
        try:
            run_slot(nxt, logdir, series, version)
        except Exception as e:
            print("slot error:", repr(e)[:200], flush=True)
            append_csv(os.path.join(logdir, "slots.csv"), SLOT_F, [{"slot_close_utc": iso(nxt), "status": "ERROR",
                       "version": version}])
        done.add(iso(nxt))
        try:
            settle(logdir)
            summarize(logdir)
        except Exception as e:  # never let a summary error stop the logging
            print("summary error:", e, flush=True)
        hook(logdir)
        print(json.dumps({"slot": iso(nxt), "done": iso(now())}), flush=True)
    settle(logdir)
    print(json.dumps(summarize(logdir))[:1500], flush=True)
    hook(logdir)


if __name__ == "__main__":
    main()
