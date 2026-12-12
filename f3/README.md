# F3 paper logger (paper only)

READ-ONLY. Public Kalshi market data only. No key, no account, no orders. Logs go to branch `f3-log`, never to main.
Built on the same design as the P15-1 paper logger (`p15/`), which it does not touch.

## Rule F3 (frozen 2026-12-10T17:08:53Z, research_b FROZEN.md)

- Series (commodities only): KXGOLD15M, KXSILVER15M, KXPLATINUM15M, KXPALLADIUM15M, KXCOPPER15M, KXWTI15M,
  KXBRENT15M, KXNATGAS15M.
- Decision time: 7 minutes (420 s) before each 15-minute close. Thursday 3 to 5 AM ET (Kalshi maintenance) is skipped.
- On the live order book: exactly one side's ask is 0.95 to 0.995 (YES ask = yes ask, NO ask = 1 - yes bid),
  yes spread 3c or less, and at least 10 contracts shown at that ask.
- Path filter: in each of the 3 one-minute candles ending at close-420, close-480 and close-540, the favoured
  side's lowest price was 0.80 or higher. YES favoured: candle yes_bid low. NO favoured: 1 - candle yes_ask high.
  A candle with no yes_bid close is skipped, exactly as in the research code (lib.fav_path, mode "l").
- Paper buy 10 contracts at the shown ask. Taker fee ceil(0.07 x 10 x P x (1-P)) cents. Hold to settlement.

## How it runs

`.github/workflows/f3_paper.yml` runs `f3/f3_paper.py log --minutes 345` (about 23 slots per run). Each run queues the
next run (self-chaining) and an hourly cron at minute 37 is the backup. The concurrency group `f3-paper` keeps one run
going and one waiting. After every slot `commit.sh` pushes `log/` to branch `f3-log`.

Per slot: list the slot's markets 45 s before the decision time, wait until 3 s after the decision time (the last
candle publishes about 1 s after the minute ends), read the candles for all markets in one call (retry up to 3 times
if the candle ending at the decision time is not there yet), then read each live order book and decide.

Stop: add a file `f3/HALT` on main, or disable the workflow in the Actions tab.

Commodity markets do not trade from about Friday 5 PM ET to Sunday 6 PM ET. Slots then log status OK with 0 markets.

## Log files (branch f3-log, folder log/)

- `slots.csv`: one row per slot (OK, PARTIAL, LATE, MISSED, ERROR, SKIP_MAINT), with error counts.
- `obs.csv`: one row per market at the decision time: book, sizes, list quotes, book decision, favoured side,
  path low, candles used, and the F3 decision (bet, path_fail, no_path, thin, wide_spread, out_of_band, ...).
- `bets.csv`: F3 paper bets. Result and net are filled in after settlement.
- `bets_nofilter.csv`: diagnostic only. The same book decision without the path filter. The summary shows what
  the filter removed (count, losses, net).
- `summary.json`: running totals, per-series results, daily results and the pass bar.

## Pass bar (all must hold, from summary.json "pass_bar")

1. At least 300 settled paper bets.
2. Over at least 2 weeks (14 days from the first bet).
3. Return per dollar above +0.3% after fees.
4. Day-bootstrap 95% lower bound above zero (whole UTC days resampled, 5000 draws).
5. Still positive with 0.5c added to every ask (fee recomputed at the higher price).
6. No day worse than -$40.

Until every line is true, F3 is not proven and gets no real money.

## Tests

`python3 f3/test_f3.py` (offline, mocked API). The workflow runs it before every logging run.
