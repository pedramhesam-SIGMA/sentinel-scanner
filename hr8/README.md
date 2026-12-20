# HR8 paper logger (SENTINEL project docs 170b and 171)

Paper only: public Kalshi and Coinbase data, no key, no account, no order.
Every 15-minute round, 8 minutes before the close, it logs the Kalshi book, the round's target and the coin's
Coinbase price for the nine coin series, a simple model probability, and two paper lines (BASE and MODEL).
Logs go to branch `hr8-log`, folder `log/` (obs.csv, summary.json). Stop: add a file `hr8/HALT` on main, or disable
the workflow `hr8-paper` in the Actions tab.
