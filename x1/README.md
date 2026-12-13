# X1 paper logger: Kalshi vs Polymarket US price-gap watcher (paper only)

READ-ONLY. Public market data from Kalshi and Polymarket US. No key, no account, no orders. Logs go to branch
`x1-log`, never to main. It does not touch the scanner, P15-1 or F3 code.

Full write-up and the frozen rule: SENTINEL project doc `claude/140_X1_CROSS_VENUE_WATCHER.md`.

## What it does

Every 60 seconds:

1. Lists full-game winner markets on Polymarket US (NFL, NBA, NHL, men's college basketball, college football)
   for games starting in the next 36 hours or started in the last 6 hours, and the open game events on Kalshi
   (KXNFLGAME, KXNBAGAME, KXNHLGAME, KXNCAAMBGAME, KXNCAAFGAME).
2. Matches each game: same date (+-1 day) and both teams mapped one to one by code or name. Anything unsure is
   logged as NO_MATCH or AMBIGUOUS and skipped.
3. Screens with list quotes, then reads the live order books of up to 40 games (best first).
4. For each game, prices the two cross-venue hedges (own team A on one site, team B on the other), walking both books
   at 10, 25, 50 and 100 contracts, after taker fees on both sites. For NFL only the tie-safe Kalshi NO leg is used.
5. FLAG when the net edge at 10 contracts is at least 1.0c and the two sites' prices are within 10c of each other.
   Re-read both books 10 s later; if the edge is still there it is a paper trade (one per game and direction per
   30 minutes).
6. Every 10 scans, settles paper trades from both sites' results and marks any SETTLEMENT MISMATCH.

## Run

`.github/workflows/x1_paper.yml` runs `x1/x1_paper.py log --minutes 345 --interval 60`, self-chaining with an hourly
cron at minute 23 as backup. Local test: `python3 x1/test_x1.py` (offline) and
`python3 x1/x1_paper.py /tmp/x1log --once` (one live scan).

Stop: add a file `x1/HALT` on main, or disable the workflow in the Actions tab.

## Log files (branch x1-log, folder log/)

- `scans.csv`: one row per scan with coverage, errors and a histogram of edges (at or above 0, 0.5c, 1c).
- `matches.csv`: each game the first time it is seen, with the Kalshi event and markets it matched (or why not).
- `near.csv`: every evaluation with net edge at or above -1.0c.
- `opps.csv`: every flag and its confirm read.
- `trades.csv`: paper trades with expected net and, after the game, the settled result.
- `summary.json`: running totals and the pass bar.
