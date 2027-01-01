# LR1 paper logger (SENTINEL project docs 180 section 6 and 196)

Paper only: public Kalshi data, no key, no account, no order.
Every 5 minutes it pretends to rest small orders in up to 8 markets that carry a Kalshi liquidity reward, adds up what the
published reward formula would pay, and uses the public trade tape to see which of those orders would have been filled.
Logs go to branch `lr1-log`, folder `log/` (daily.csv, fills.csv, picks.csv, state.json, summary.json). It ends by itself
after 14 valid days. Stop earlier: add a file `lr1/HALT` on main, or disable the workflow `lr1-paper` in the Actions tab.
