"""ANN Strategy V3 billing charts, FULL history: each coin's first day of Binance spot data up to Nov 06, 2025,
then Binance futures prices to Dec 11, 2026 (spot files stop in Oct 2026). Same simulation as
12172026-ann-v3-equity-last13m-zero-cost.py; cost per order is an argument (0 for the contract).
  python 12172026-ann-v3-equity-full-zero-cost.py <ann_data.json> <ann_fut.json.gz> <out.json> [fee]
"""
import gzip, json, sys
import numpy as np, pandas as pd
sys.path.insert(0, r"C:\Users\Xlythe\quantlab\backend")
from services.strategies.ann_strategy_v2 import prev_period_stats
from services.strategies.ann_strategy_v3 import _bias, prev_volume_avg
CUT = int(pd.Timestamp("2025-11-06", tz="UTC").timestamp()); DAY = 86400
FEE = float(sys.argv[4]) if len(sys.argv) > 4 else 0.0
SIDES = {"both": (True, True), "long": (True, False)}
def daily(df, vm, fd, sname):
    df = df.reset_index(drop=True); t = df["time"].to_numpy("int64"); op = df["open"].to_numpy(float)
    prev_o4, _ = prev_period_stats(df, "1D")
    x = (((df["open"] + df["high"] + df["low"] + df["close"]) / 4).to_numpy(float) - prev_o4) / prev_o4
    vol = df["volume"].to_numpy(float); vavg = prev_volume_avg(vol)
    bar = np.append(op[1:] / op[:-1] - 1, 0.0)
    lo, sh = SIDES[sname]
    b = pd.Series(_bias(x, vol, vavg, fd, vm)).ffill().fillna(0).to_numpy()
    pos = np.where((b > 0) & lo, 1, np.where((b < 0) & sh, -1, 0))
    held = np.concatenate([[0], pos[:-1]]); turn = np.abs(held - np.concatenate([[0], held[:-1]]))
    lr = np.log1p(np.maximum(held * bar, -0.999)) + np.log1p(-turn * FEE)
    return pd.Series(lr, index=t // DAY).groupby(level=0).sum()
A = json.load(open(sys.argv[1])); fut = json.load(gzip.open(sys.argv[2], "rt"))["klines"]; out = {}
for sym, a in A.items():
    spot = pd.read_parquet(rf"C:\Users\Xlythe\quantlab\backend\data\binance\{sym}_15m.parquet")
    F = pd.DataFrame(fut[sym], columns=["time", "open", "high", "low", "close", "volume"])
    out[sym] = {}
    for lab, (vm, fd, sn) in (("pick", (a["vol"], a["fade"], a["sides"])), ("default", (1.0, 18.0, "both"))):
        s1 = daily(spot, vm, fd, sn); s1 = s1[s1.index * DAY < CUT]
        s2 = daily(F, vm, fd, sn); s2 = s2[s2.index * DAY >= CUT]
        s = pd.concat([s1, s2]); eq = (np.exp(s.cumsum()) - 1) * 100
        out[sym][lab] = [[int(s.index[0] * DAY - DAY), 0.0]] + [[int(d * DAY), float(v)] for d, v in eq.items()]
    out[sym]["start"] = int(s.index[0] * DAY)
    print(sym, pd.to_datetime(out[sym]["start"], unit="s").date(), "own", round(out[sym]["pick"][-1][1], 2),
          "| standard", round(out[sym]["default"][-1][1], 2))
json.dump(out, open(sys.argv[3], "w"))
