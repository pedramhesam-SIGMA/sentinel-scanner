import datetime as dt, sys, os
sys.path.insert(0, os.path.dirname(__file__))
import p15_paper as p

D = p.decide
# YES in band, tight, deep
assert D(0.985, 0.99, 50, 50) == ("bet", "yes", 0.99, 50)
# NO in band: yes bid 0.015 ask 0.02 -> NO ask 0.985, size = yes bid size
assert D(0.015, 0.02, 30, 5) == ("bet", "no", 0.985, 30)
# band edges inclusive
assert D(0.97, 0.981, 20, 20)[0] == "bet"
assert D(0.99, 0.995, 20, 20)[0] == "bet"
assert D(0.995, 0.996, 20, 20)[0] == "out_of_band"
assert D(0.97, 0.9809, 20, 20)[0] == "out_of_band"
# spread > 3c
assert D(0.95, 0.985, 20, 20)[0] == "wide_spread"
assert D(0.955, 0.985, 20, 20)[0] == "bet"   # exactly 3c
# thin
assert D(0.985, 0.99, 50, 9.99)[0] == "thin"
# crossed / missing
assert D(0.99, 0.99, 5, 5)[0] == "crossed"
assert D(None, 0.99, 5, 5)[0] == "no_quote"
assert D(0.0, 0.99, 5, 5)[0] == "no_quote"
# mid market
assert D(0.5, 0.51, 5, 5)[0] == "out_of_band"
# fee: 10 at 0.99 -> 1c; at 0.981 -> ceil(0.07*10*0.981*0.019*100)=ceil(1.30)=2c
assert p.fee(10, 0.99) == 0.01 and p.fee(10, 0.981) == 0.02
# maintenance: Thursday 3:00-4:59 ET
et = p.ET
assert p.is_maint(dt.datetime(2026, 12, 3, 3, 10, tzinfo=et))
assert p.is_maint(dt.datetime(2026, 12, 3, 4, 55, tzinfo=et))
assert not p.is_maint(dt.datetime(2026, 12, 3, 5, 0, tzinfo=et))
assert not p.is_maint(dt.datetime(2026, 12, 2, 3, 10, tzinfo=et))
print("all tests pass")
