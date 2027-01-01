#!/usr/bin/env python3
"""SENTINEL LR1 paper logger (project docs 180 section 6 and 196). PAPER ONLY: public Kalshi data, no key, no account, no order.

Every 5 minutes it pretends to keep resting orders in up to 8 markets that have a Kalshi liquidity reward, adds up the
reward the formula would pay, and checks the public trade tape for the fills those orders would have had.
Four separate paper books: arm A (1 cent behind the best bid) and arm B (at the best bid), each with two fill models:
touch (any print at our price or worse fills us up to its size) and through (only a print worse than our price, then in full).
Usage: python3 lr1_paper.py LOGDIR [--minutes N] [--once]"""
import csv, datetime as dt, json, math, os, random, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

VERSION = "lr1-1.1"
HOSTS = ["https://api.elections.kalshi.com/trade-api/v2", "https://external-api.kalshi.com/trade-api/v2"]
ET = ZoneInfo("America/New_York")
COUNT_FROM, LAST_DAY = dt.date(2027, 1, 2), dt.date(2027, 1, 22)
DAYS, MIN_COVER, POLL = 14, 0.80, 300
CATS = {"Science and Technology", "Climate and Weather", "Economics"}
SLOTS, PER_SERIES, SIDE_USD, HAIRCUT, MAX_ACCRUE = 8, 2, 25.0, 0.60, 600
DAY_STOP, TOTAL_STOP, MOVE_STOP = -20.0, -60.0, 0.05
BOOKS = [("A", "touch"), ("A", "through"), ("B", "touch"), ("B", "through")]
EPS = 1e-9
DAY_F = ["date_et", "book", "polls_ok", "trading_usd", "reward_formula_usd", "reward_counted_usd", "net_usd", "stop_hit", "valid_day", "counted"]
FILL_F = ["utc", "book", "ticker", "action", "side", "price", "contracts", "fee", "cash_change"]
PICK_F = ["utc", "book", "ticker", "event", "action", "est_reward_day", "pool_day"]


# ---------- reading ----------
def get(path, **q):
    err, start = None, time.time()
    for i in range(40):
        if time.time() - start > 45:
            break
        try:
            u = HOSTS[i % 2] + path + ("?" + urllib.parse.urlencode(q, doseq=True) if q else "")
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "sentinel-lr1-paper"}), timeout=25) as r:
                time.sleep(0.1)
                return json.load(r)
        except urllib.error.HTTPError as e:
            err = e
            if e.code == 404:
                return None
        except Exception as e:
            err = e
        time.sleep(0.5 + random.random())
    raise RuntimeError(f"{path}: {err}")


def num(x, d=0.0):
    try:
        v = float(x)
        return v if math.isfinite(v) else d
    except (TypeError, ValueError):
        return d


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def programs():
    out, cur = [], ""
    while True:
        d = get("/incentive_programs", status="active", limit=1000, **({"cursor": cur} if cur else {})) or {}
        out += [p for p in d.get("incentive_programs") or [] if p.get("incentive_type") == "liquidity"]
        cur = d.get("next_cursor") or d.get("cursor")
        if not cur:
            return out


def markets(tickers):
    out = {}
    for i in range(0, len(tickers), 100):
        for m in (get("/markets", tickers=",".join(tickers[i:i + 100]), limit=1000) or {}).get("markets") or []:
            out[m["ticker"]] = m
    return out


def orderbooks(tickers):
    """ticker -> {"yes": [(price, size) best first], "no": [...]}"""
    out = {}
    for i in range(0, len(tickers), 50):
        for o in (get("/markets/orderbooks", tickers=tickers[i:i + 50]) or {}).get("orderbooks") or []:
            b = o.get("orderbook_fp") or {}
            out[o["ticker"]] = {s: sorted(((round(num(p), 4), num(q)) for p, q in b.get(s + "_dollars") or [] if num(q) > 0), reverse=True)
                                for s in ("yes", "no")}
    return out


def trades(ticker, t0, t1):
    """prints with t0 < time <= t1: list of (maker side that was hit, price of that side, size)"""
    out, cur = [], ""
    while True:
        d = get("/markets/trades", ticker=ticker, min_ts=int(t0), max_ts=int(t1) + 1, limit=1000, **({"cursor": cur} if cur else {})) or {}
        for x in d.get("trades") or []:
            t = ts(x.get("created_time"))
            if t is None or not t0 < t <= t1 or x.get("is_block_trade"):
                continue
            hit = "no" if (x.get("taker_outcome_side") or x.get("taker_side")) == "yes" else "yes"
            out.append((hit, round(num(x.get(hit + "_price_dollars")), 4), num(x.get("count_fp"))))
        cur = d.get("cursor")
        if not cur or not d.get("trades"):
            return out


# ---------- rules ----------
def share(levels, price, n, target, df):
    """our part of one side's score in one snapshot, with our n contracts added at price. None if the side misses the target size."""
    lv = dict(levels)
    lv[price] = lv.get(price, 0.0) + n
    cum, ref, tot, own = 0.0, None, 0.0, 0.0
    for p in sorted(lv, reverse=True):
        cum += lv[p]
        if ref is None and cum >= target / 5 - EPS:
            ref = p
        mult = 1.0 if ref is None or p >= ref - EPS else df ** round((ref - p) * 100)
        tot += lv[p] * mult
        if abs(p - price) < EPS:
            own = n * mult
        if cum >= target - EPS:
            return own / tot
    return None


def side_ok(levels, target):
    return sum(q for _, q in levels) >= target - EPS


def snapshot(book, orders, target, df):
    """(our yes share + our no share) / 2, or 0 if the snapshot would not count. orders: side -> (price, n)"""
    tot = 0.0
    for s in ("yes", "no"):
        if s in orders:
            x = share(book[s], orders[s][0], orders[s][1], target, df)
            if x is None:
                return 0.0
            tot += x
        elif not side_ok(book[s], target):
            return 0.0
    return tot / 2


def quote(book, arm, side):
    """(price, contracts) of our pretend order on one side, or None"""
    if not book[side]:
        return None
    p = round(book[side][0][0] - (0.01 if arm == "A" else 0.0), 4)
    if not 0.05 - EPS <= p <= 0.95 + EPS:
        return None
    return p, int(SIDE_USD / p + EPS)


def taker_fee(n, p, mult=1.0):
    return math.ceil(7 * mult * n * p * (1 - p) - 1e-7) / 100


def maker_fee(n, p, mult, charged):
    return math.ceil(1.75 * mult * n * p * (1 - p) - 1e-7) / 100 if charged else 0.0


def filled(tape, side, price, n, model):
    hits = [(p, q) for s, p, q in tape if s == side]
    if model == "touch":
        return min(float(n), sum(q for p, q in hits if p <= price + EPS))
    return float(n) if any(p < price - EPS for p, q in hits) else 0.0


def sell_value(levels, n, mult):
    """money for selling n contracts into the bids now, taker fee taken off; what the book cannot take is worth 0. -> (money, sold)"""
    left, cash = n, 0.0
    for p, q in levels:
        k = min(left, q)
        if k > EPS:
            cash += k * p - taker_fee(k, p, mult)
            left -= k
    return max(cash, 0.0), n - left


def mid(book, side):
    o = "no" if side == "yes" else "yes"
    if not book[side]:
        return 0.0
    ask = 1 - book[o][0][0] if book[o] else 1.0
    return (book[side][0][0] + ask) / 2


def rank(now, series, held=()):
    """candidate markets, best estimated reward for arm A first"""
    pr = {}
    for p in programs():
        if series.get(p["series_ticker"], {}).get("category") in CATS and ts(p["start_date"]) <= now < ts(p["end_date"]) \
                and int(num(p.get("discount_factor_bps"))) > 0:
            pr.setdefault(p["market_ticker"], []).append(p)
    ms = markets(sorted(pr))
    keep = {}
    for t, m in ms.items():
        end = min(x for x in (ts(m.get("close_time")), ts(m.get("expected_expiration_time")), ts(m.get("occurrence_datetime"))) if x)
        yb, nb = num(m.get("yes_bid_dollars")), num(m.get("no_bid_dollars"))
        if m.get("status") == "active" and m.get("price_level_structure") == "linear_cent" and (
                t in held or (end - now >= 48 * 3600 and 0.10 - EPS <= yb <= 0.90 + EPS and yb + nb >= 0.90 - EPS)):
            p = max(pr[t], key=lambda p: num(p["period_reward"]) / max(ts(p["end_date"]) - ts(p["start_date"]), 1))
            s = series[p["series_ticker"]]
            keep[t] = {"ticker": t, "event": m["event_ticker"], "series": p["series_ticker"], "end": end, "prog_end": ts(p["end_date"]),
                       "pool": num(p["period_reward"]) / 10000 * 86400 / max(ts(p["end_date"]) - ts(p["start_date"]), 86400),
                       "target": num(p["target_size_fp"]), "df": num(p["discount_factor_bps"]) / 10000,
                       "mult": num(s.get("fee_multiplier"), 1.0), "maker": "maker" in (s.get("fee_type") or "")}
    obs = orderbooks(sorted(keep))
    for t, c in keep.items():
        c["est"] = 0.0
        if t in obs:
            q = {s: quote(obs[t], "A", s) for s in ("yes", "no")}
            if all(q.values()):
                c["est"] = round(c["pool"] * snapshot(obs[t], q, c["target"], c["df"]), 4)
    return dict(sorted(keep.items(), key=lambda x: (-x[1]["est"], x[0])))


# ---------- books ----------
def new_book():
    return {"cash": 0.0, "reward": 0.0, "mk": {}, "banned": [], "day": None, "day_eq": 0.0, "day_rw": 0.0, "day_stop": False,
            "ended": False, "any_stop": False, "last_eq": 0.0}


def equity(bk, obs):
    """cash plus what the open contracts would bring now; a market that could not be read keeps its last value"""
    e = bk["cash"]
    for t, m in bk["mk"].items():
        if t in obs:
            m["val"] = sum(sell_value(obs[t][s], m["pos"][s], m["mult"])[0] for s in ("yes", "no") if m["pos"][s] > EPS)
        e += m["val"] if m["pos"]["yes"] + m["pos"]["no"] > EPS else 0.0
    return e


class Run:
    def __init__(self, st, logdir):
        self.st, self.dir = st, logdir
        self.series, self.series_day = {}, None

    def write(self, name, fields, row):
        p = os.path.join(self.dir, name)
        new = not os.path.exists(p)
        with open(p, "a", newline="") as fh:
            w = csv.DictWriter(fh, fields, lineterminator="\n")
            if new:
                w.writeheader()
            w.writerow(row)

    def cash(self, name, bk, t, action, side, price, n, fee, change, now):
        bk["cash"] += change
        self.write("fills.csv", FILL_F, {"utc": iso(now), "book": name, "ticker": t, "action": action, "side": side, "price": f"{price:.4f}",
                                         "contracts": f"{n:.2f}", "fee": f"{fee:.2f}", "cash_change": f"{change:.4f}"})

    def flatten(self, name, bk, t, obs, now, why):
        m = bk["mk"][t]
        if t in obs:
            m["orders"] = {}
        for s in ("yes", "no"):
            if m["pos"][s] > EPS and t in obs:
                v, sold = sell_value(obs[t][s], m["pos"][s], m["mult"])
                if sold > EPS:
                    self.cash(name, bk, t, "SELL " + why, s, v / sold, sold, 0.0, v, now)
                    m["pos"][s] -= sold
                    if m["pos"][s] <= EPS:
                        m["pos"][s], m["cost"][s] = 0.0, 0.0

    def settle_interval(self, name, arm, model, bk, t, obs, tapes, now):
        """fills and reward of the interval that just ended, for one market of one book"""
        m = bk["mk"][t]
        dtm = max(0.0, min(now - m["t0"], MAX_ACCRUE, m["prog_end"] - m["t0"]))
        earn = dict(m["orders"])
        for s, (p, n) in list(m["orders"].items()):
            k = filled(tapes[t], s, p, n, model)
            for q, size in obs.get(t, {}).get("no" if s == "yes" else "yes", []):   # a bid that crosses our order would have hit it
                if q + p > 1 + EPS or (model == "touch" and q + p > 1 - EPS):
                    k = min(float(n), k + size) if model == "touch" else float(n)
            if k > EPS:
                f = maker_fee(k, p, m["mult"], m["maker"])
                m["cost"][s] = (m["cost"][s] * m["pos"][s] + p * k) / (m["pos"][s] + k)
                m["pos"][s] += k
                earn.pop(s)
                self.cash(name, bk, t, "FILL", s, p, k, f, -p * k - f, now)
        pair = min(m["pos"]["yes"], m["pos"]["no"])
        if pair > EPS:
            self.cash(name, bk, t, "PAIR", "both", 1.0, pair, 0.0, pair, now)
            for s in ("yes", "no"):
                m["pos"][s] -= pair
                if m["pos"][s] <= EPS:
                    m["pos"][s], m["cost"][s] = 0.0, 0.0
        if earn and m["s0"] is not None:
            a = snapshot(m["b0"], earn, m["target"], m["df"]) if len(earn) < len(m["orders"]) else m["s0"]
            r = m["pool"] * dtm / 86400 * (a + snapshot(obs[t], earn, m["target"], m["df"])) / 2
            bk["reward"] += r
            bk["day_rw"] += r
        m["t0"], m["orders"], m["s0"], m["b0"] = now, {}, None, None

    def choose(self, name, bk, cands, now, full):
        """fill empty places; on a full re-rank, flat markets that are no longer in the best 8 leave first"""
        def pick(taken):
            got = []
            for t, c in cands.items():
                if len(taken) + len(got) >= SLOTS:
                    break
                alln = taken + got
                if c["est"] <= 0 or t in alln or t in bk["banned"] or c["end"] - now < 48 * 3600 or not c["fresh"] \
                        or any(x["event"] == c["event"] for x in (bk["mk"].get(y) or cands[y] for y in alln)) \
                        or sum((bk["mk"].get(y) or cands[y])["series"] == c["series"] for y in alln) >= PER_SERIES:
                    continue
                got.append(t)
            return got
        if full:
            holding = [t for t, m in bk["mk"].items() if m["pos"]["yes"] + m["pos"]["no"] > EPS or m["orders"]]
            want = holding + pick(holding)
            for t in [t for t in bk["mk"] if t not in want]:
                self.log_pick(name, bk["mk"][t], "LEAVE", now)
                del bk["mk"][t]
        for t in pick(list(bk["mk"])):
            bk["mk"][t] = {k: v for k, v in cands[t].items() if k != "fresh"} | {"pos": {"yes": 0.0, "no": 0.0}, "cost": {"yes": 0.0, "no": 0.0},
                           "orders": {}, "s0": None, "b0": None, "t0": now, "val": 0.0, "leaving": False}
            self.log_pick(name, bk["mk"][t], "ENTER", now)

    def log_pick(self, name, m, action, now):
        self.write("picks.csv", PICK_F, {"utc": iso(now), "book": name, "ticker": m["ticker"], "event": m["event"], "action": action,
                                         "est_reward_day": f"{m['est']:.2f}", "pool_day": f"{m['pool']:.2f}"})

    def close_day(self, name, bk, day):
        polls = self.st["polls"].get(day, 0)
        tr = bk["last_eq"] - bk["day_eq"]
        ok = polls >= MIN_COVER * 86400 / POLL
        self.write("daily.csv", DAY_F, {"date_et": day, "book": name, "polls_ok": polls, "trading_usd": f"{tr:.4f}",
                   "reward_formula_usd": f"{bk['day_rw']:.4f}", "reward_counted_usd": f"{HAIRCUT * bk['day_rw']:.4f}",
                   "net_usd": f"{tr + HAIRCUT * bk['day_rw']:.4f}", "stop_hit": int(bk["day_stop"] or bk["ended"]), "valid_day": int(ok),
                   "counted": int(dt.date.fromisoformat(day) >= COUNT_FROM)})
        bk.update(day_eq=bk["last_eq"], day_rw=0.0, day_stop=False)

    def step(self, now):
        st = self.st
        today = dt.datetime.fromtimestamp(now, ET).date()
        # a new day: close the old one on its last values
        if st["day"] != str(today):
            if st["day"]:
                for a, f in BOOKS:
                    self.close_day(f"{a}-{f}", st["books"][f"{a}-{f}"], st["day"])
            st["day"] = str(today)
            st["rerank"] = True
            if today >= COUNT_FROM and not st["counting"]:
                st["counting"] = True       # the test starts flat with empty books
                st["books"] = {f"{a}-{f}": new_book() for a, f in BOOKS}
        books = st["books"]
        union = sorted({t for b in books.values() for t in b["mk"]})
        obs, info, tapes, ok = {}, {}, {}, True
        if union:
            info, obs = markets(union), orderbooks(union)
            obs = {t: o for t, o in obs.items() if t in info}
            if any(t not in obs and info.get(t, {"status": "active"}).get("status") == "active" for t in union):
                ok = False
            for t in union:
                try:
                    tapes[t] = None
                    lo = min(b["mk"][t]["t0"] for b in books.values() if t in b["mk"])
                    tapes[t] = trades(t, lo, now)
                except Exception as e:
                    ok = False
                    obs.pop(t, None)
                    print(f"trades {t}: {e}", file=sys.stderr)
        # fresh list of candidates: at the start, every hour, and at once on a new day
        cands = None
        if st["rerank"] or now - st["ranked"] >= 3600:
            try:
                if self.series_day != str(today) or not self.series:
                    self.series = {x["ticker"]: {k: x.get(k) for k in ("category", "fee_type", "fee_multiplier")}
                                    for x in (get("/series") or {}).get("series") or [] if x.get("category") in CATS}
                    self.series_day = str(today)
                cands = rank(now, self.series, set(union))
                for c in cands.values():
                    c["fresh"] = True
            except Exception as e:
                ok = False
                print(f"rank: {e}", file=sys.stderr)
        for a, f in BOOKS:
            name = f"{a}-{f}"
            bk = books[name]
            for t in list(bk["mk"]):
                m = bk["mk"][t]
                i = info.get(t)
                if i and i.get("result") in ("yes", "no"):
                    if tapes.get(t) is None:
                        continue             # settle only after the last prints are read
                    m["s0"] = None           # no reward for the closing interval
                    self.settle_interval(name, a, f, bk, t, obs, {t: trades(t, m["t0"], now)}, now)
                    for s in ("yes", "no"):
                        if m["pos"][s] > EPS:
                            self.cash(name, bk, t, "SETTLED", s, float(i["result"] == s), m["pos"][s], 0.0, m["pos"][s] * (i["result"] == s), now)
                    del bk["mk"][t]
                    continue
                if t not in obs or not i:
                    continue                 # not read: orders, clock and last value stay as they were
                if t in tapes and tapes[t] is not None:
                    own = [x for x in tapes[t]] if m["t0"] == min(b["mk"][t]["t0"] for b in books.values() if t in b["mk"]) else trades(t, m["t0"], now)
                    self.settle_interval(name, a, f, bk, t, obs, {t: own}, now)
                if i.get("status") != "active":
                    continue
                if cands is not None and t in cands:
                    m.update({k: cands[t][k] for k in ("pool", "target", "df", "prog_end", "end", "est")})
                elif cands is not None:
                    m["leaving"] = True      # no reward program any more
                if m["end"] - now <= 24 * 3600 or now >= m["prog_end"] + 3600:
                    m["leaving"] = True
                for s in ("yes", "no"):
                    if m["pos"][s] > EPS and mid(obs[t], s) <= m["cost"][s] - MOVE_STOP + EPS and t not in bk["banned"]:
                        bk["banned"].append(t)
                        m["leaving"] = True
                if m["leaving"] or bk["ended"] or bk["day_stop"]:
                    self.flatten(name, bk, t, obs, now, "leave")
                    if m["pos"]["yes"] + m["pos"]["no"] <= EPS and m["leaving"]:
                        self.log_pick(name, m, "LEAVE", now)
                        del bk["mk"][t]
            eq = equity(bk, obs)
            net_day, net_all = eq - bk["day_eq"] + HAIRCUT * bk["day_rw"], eq + HAIRCUT * bk["reward"]
            if net_all <= TOTAL_STOP or net_day <= DAY_STOP:
                bk["any_stop"] = True
                bk["ended"] = bk["ended"] or net_all <= TOTAL_STOP
                bk["day_stop"] = True
                for t in list(bk["mk"]):
                    self.flatten(name, bk, t, obs, now, "stop")
                eq = equity(bk, obs)
            bk["last_eq"] = eq
            if cands is not None and not bk["ended"] and not bk["day_stop"]:
                self.choose(name, bk, cands, now, st["rerank"])
        # place the pretend orders for the next 5 minutes
        need = sorted({t for b in books.values() for t in b["mk"] if t not in obs})
        if need:
            try:
                obs.update({t: o for t, o in orderbooks(need).items() if t not in union})
            except Exception as e:
                ok = False
                print(f"books: {e}", file=sys.stderr)
        for a, f in BOOKS:
            bk = books[f"{a}-{f}"]
            for t, m in bk["mk"].items():
                if t not in obs or m["leaving"] or bk["ended"] or bk["day_stop"] or (t in info and info[t].get("status") != "active"):
                    continue
                o = {s: quote(obs[t], a, s) for s in ("yes", "no") if m["pos"][s] <= EPS}
                m["orders"] = {s: q for s, q in o.items() if q}
                m["b0"] = obs[t]
                m["s0"] = snapshot(obs[t], m["orders"], m["target"], m["df"]) if m["orders"] else None
                m["t0"] = now
        if cands is not None:
            st["ranked"], st["rerank"] = now, False
        if ok:
            st["polls"][str(today)] = st["polls"].get(str(today), 0) + 1
        st["last"] = now
        return ok

    def save(self):
        p = os.path.join(self.dir, "state.json")
        json.dump(self.st, open(p + ".tmp", "w"), separators=(",", ":"))
        os.replace(p + ".tmp", p)
        s = summary(self.dir, self.st)
        json.dump(s, open(os.path.join(self.dir, "summary.json"), "w"), indent=1)
        return s


def summary(logdir, st):
    p = os.path.join(logdir, "daily.csv")
    rows = list(csv.DictReader(open(p))) if os.path.exists(p) else []
    out, v, done = {}, "RUNNING", False
    for a, f in BOOKS:
        name = f"{a}-{f}"
        d = [r for r in rows if r["book"] == name and r["counted"] == "1" and r["valid_day"] == "1"][:DAYS]
        x = [float(r["net_usd"]) for r in d]
        lo = None
        if len(x) >= 5:
            g = random.Random(1)
            lo = round(sorted(sum(g.choice(x) for _ in x) / len(x) for _ in range(4000))[200], 2)
        bk = st["books"][name]
        out[name] = {"valid_days": len(x), "net_usd": round(sum(x), 2), "trading_usd": round(sum(float(r["trading_usd"]) for r in d), 2),
                     "reward_counted_usd": round(sum(float(r["reward_counted_usd"]) for r in d), 2), "net_per_day": round(sum(x) / len(x), 2) if x else None,
                     "lower95_per_day": lo, "stop_hit": bk["any_stop"], "markets_now": len(bk["mk"]),
                     "open_usd_now": round(sum(m["val"] for m in bk["mk"].values() if m["pos"]["yes"] + m["pos"]["no"] > EPS), 2),
                     "net_since_start": round(bk["last_eq"] + HAIRCUT * bk["reward"], 2)}
    A = [out["A-touch"], out["A-through"]]
    n = min(x["valid_days"] for x in A)
    day = dt.date.fromisoformat(st["day"]) if st["day"] else COUNT_FROM
    if st["counting"]:
        if n >= DAYS:
            done = True
            v = "PASS" if all(x["net_usd"] > 0 for x in A) and min(A, key=lambda x: x["net_usd"])["lower95_per_day"] > 0 \
                and not any(x["stop_hit"] for x in A) else "FAIL"
        elif day > LAST_DAY:
            v, done = "FAIL" if any(x["stop_hit"] for x in A) else "INCONCLUSIVE", True
        elif any(x["stop_hit"] for x in A):
            v = "FAIL"
    return {"version": VERSION, "last_poll_utc": iso(st["last"]) if st["last"] else None, "counting": st["counting"], "day_et": st["day"],
            "polls_by_day": st["polls"], "verdict": v, "done": done, "books": out, "note": "paper only, nothing is proven"}


def load(logdir):
    p = os.path.join(logdir, "state.json")
    if os.path.exists(p):
        return json.load(open(p))
    return {"day": None, "counting": False, "ranked": 0, "rerank": True, "polls": {}, "last": None, "books": {f"{a}-{f}": new_book() for a, f in BOOKS}}


def main():
    logdir = sys.argv[1]
    os.makedirs(logdir, exist_ok=True)
    mins = float(sys.argv[sys.argv.index("--minutes") + 1]) if "--minutes" in sys.argv else 0
    run, stop, n = Run(load(logdir), logdir), time.time() + mins * 60, 0
    while True:
        backup = json.dumps(run.st)
        sizes = {x: os.path.getsize(os.path.join(logdir, x)) for x in ("daily.csv", "fills.csv", "picks.csv") if os.path.exists(os.path.join(logdir, x))}
        try:
            run.step(time.time())
        except Exception as e:          # a broken poll leaves no trace: old state, old log lines, the next poll catches up from the tape
            print(f"{iso(time.time())} poll failed: {e!r}", file=sys.stderr)
            run.st = json.loads(backup)
            for x in ("daily.csv", "fills.csv", "picks.csv"):
                p = os.path.join(logdir, x)
                if os.path.exists(p):
                    os.truncate(p, sizes[x]) if x in sizes else os.remove(p)
        s = run.save()
        n += 1
        last = s["done"] or "--once" in sys.argv or time.time() + POLL > stop
        if n % 3 == 1 or last:
            c = os.path.join(os.path.dirname(os.path.abspath(logdir)), "commit.sh")
            if os.path.exists(c):
                subprocess.run(["bash", c], check=False)
        if last:
            print(json.dumps(s))
            return
        time.sleep(max(1, POLL - time.time() % POLL))


if __name__ == "__main__":
    main()
