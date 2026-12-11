"""ANN v3 on 7 new coins: sides (both / long / short) x volume check (1 / off) x fade %, walk-forward per coin.

Same method as the Dec 10 test on BTC/ETH/BNB/RUNE (ann_v3_wf.py): V3's own signal code, signal at bar
close, fill next bar open, 1x. Walk-forward = anchored train (all data before the window, min 2 yrs),
6-month test windows, fade picked per window by plateau score (mean of itself +-2 grid steps).
Research data: SPOT, up to Nov 05, 2025 (the ANN holdout Nov 06, 2025 - Nov 06, 2026 stays sealed).

Different from Dec 10: picks and the sides/volume choice use REAL FEES (0.05% per order, Binance futures
taker), and every result is also shown at zero cost (comparable with Dec 10) and at demo cost (0.25% per
order, what Binance demo-fapi charges, i.e. what Nexa staging's demo accounts will see).

Then, with the settings fixed, ONE run on the sealed period: spot (to the end of local data) and
Binance FUTURES (Nov 06, 2025 -> now), which is what the live rules will read.
"""
import gzip
import json
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, r"C:\Users\Xlythe\quantlab\backend")
from services.strategies.ann_strategy_v2 import prev_period_stats  # noqa: E402
from services.strategies.ann_strategy_v3 import _bias, prev_volume_avg  # noqa: E402

SCR = r"C:\Users\Xlythe\AppData\Local\Temp\claude\s\631755077931\scratchpad"
COINS = sys.argv[1].split(",") if len(sys.argv) > 1 else \
    ["SUSDT", "ZECUSDT", "DUSKUSDT", "MTLUSDT", "BNBUSDT", "SANDUSDT", "POLUSDT"]
OUT = sys.argv[2] if len(sys.argv) > 2 else SCR + r"\ann_v3_wf7.json"
CUT = int(pd.Timestamp("2025-11-06", tz="UTC").timestamp())
FADES = [0.0] + [float(f) for f in range(5, 26)]
VOLS = [1.0, 0.0]
SIDES = {"both": (True, True), "long": (True, False), "short": (False, True)}
COSTS = {"zero": 0.0, "fee": 0.0005, "demo": 0.0025}
import os
PICK_COST = os.environ.get("PICK_COST", "fee")
NO_SEALED = os.environ.get("NO_SEALED") == "1"
# Declared Dec 11, 2026 from the walk-forward ONLY (rule: best test Sharpe at real fees; when another option is
# within 0.10 Sharpe with a higher return AND a smaller drawdown, take that one). (vol_mult, sides, fade_pct)
DECLARED = {
    "SUSDT": (1.0, "long", 13.0), "ZECUSDT": (1.0, "long", 13.0), "DUSKUSDT": (1.0, "long", 12.0),
    "MTLUSDT": (1.0, "long", 18.0), "BNBUSDT": (1.0, "long", 10.0), "SANDUSDT": (1.0, "long", 19.0),
    "POLUSDT": (1.0, "long", 25.0),
}
DAY = 86400
Y25 = int(pd.Timestamp("2025-01-01", tz="UTC").timestamp())


def sharpe(d):
    d = d[np.isfinite(d)]
    if d.size < 30 or d.std(ddof=1) == 0:
        return np.nan
    return d.mean() / d.std(ddof=1) * np.sqrt(365)


def ann_ret(logd):
    return (np.exp(np.nansum(logd) * 365 / max(len(logd), 1)) - 1) * 100


def tot_ret(logd):
    return (np.exp(np.nansum(logd)) - 1) * 100


def max_dd(logd):
    eq = np.cumsum(np.nan_to_num(logd))
    return (np.exp((eq - np.maximum.accumulate(np.maximum(eq, 0))).min()) - 1) * 100


class Series:
    """Per-config daily log returns (at each cost) and entries, for one price history."""

    def __init__(self, df):
        df = df.reset_index(drop=True)
        self.t = df["time"].to_numpy("int64")
        op = df["open"].to_numpy(float)
        prev_o4, _ = prev_period_stats(df, "1D")
        o4 = ((df["open"] + df["high"] + df["low"] + df["close"]) / 4).to_numpy(float)
        self.x = (o4 - prev_o4) / prev_o4
        self.vol = df["volume"].to_numpy(float)
        self.vavg = prev_volume_avg(self.vol)
        self.bar_ret = np.append(op[1:] / op[:-1] - 1, 0.0)  # bar t open -> bar t+1 open
        day = self.t // DAY
        self.didx = day - day[0]
        self.ndays = int(self.didx[-1]) + 1
        self.day_ts = (np.arange(self.ndays) + day[0]) * DAY
        self.close = df["close"].to_numpy(float)

    def run(self, vm, fd, sname):
        lo, sh = SIDES[sname]
        b = pd.Series(_bias(self.x, self.vol, self.vavg, fd, vm)).ffill().fillna(0).to_numpy()
        pos = np.where((b > 0) & lo, 1, np.where((b < 0) & sh, -1, 0))
        held = np.concatenate([[0], pos[:-1]])            # signal at t-1 close, held over bar t
        turn = np.abs(held - np.concatenate([[0], held[:-1]]))  # orders at bar t open
        gross = np.log1p(np.maximum(held * self.bar_ret, -0.999))  # a >100% move against = a wipe-out, not a dropped day
        out = {}
        for cn, c in COSTS.items():
            lr = gross + np.log1p(-turn * c)
            out[cn] = np.bincount(self.didx, weights=lr, minlength=self.ndays)
        prevp = np.concatenate([[0], pos[:-1]])
        ent = ((pos != prevp) & (pos != 0)).astype(float)
        out["ent"] = np.bincount(self.didx, weights=ent, minlength=self.ndays)
        return out


def windows(day_ts):
    first = pd.Timestamp(day_ts[0], unit="s", tz="UTC")
    start = first + pd.DateOffset(years=2)
    b = pd.Timestamp(year=start.year, month=1 if start.month == 1 and start.day == 1 else (7 if start.month <= 7 else 1), day=1, tz="UTC")
    if b < start:
        b = pd.Timestamp(year=start.year + (1 if start.month > 7 else 0), month=1 if start.month > 7 else 7, day=1, tz="UTC")
    out, end = [], pd.Timestamp(CUT, unit="s", tz="UTC")
    while b < end:
        e = min(b + pd.DateOffset(months=6), end)
        out.append((int(b.timestamp()), int(e.timestamp())))
        b = b + pd.DateOffset(months=6)
    return out


def pick_fade(res, vm, sname, mask):
    raw = np.array([sharpe(np.expm1(res[(vm, f, sname)][PICK_COST][mask])) for f in FADES])
    sc = raw.copy()
    for i in range(1, len(FADES)):                        # plateau: +-2 grid steps among 5..25
        lo, hi = max(1, i - 2), min(len(FADES), i + 3)
        sc[i] = np.nanmean(raw[lo:hi])
    best = np.nanmax(sc)
    ties = [FADES[i] for i in range(len(FADES)) if sc[i] >= best - 1e-12]
    return ties[len(ties) // 2], {int(f): round(float(r), 2) for f, r in zip(FADES, raw)}


def period_stats(r, mask, closes_first_last):
    o = {}
    for cn in COSTS:
        o[cn] = {"ret": round(tot_ret(r[cn][mask]), 1), "sharpe": round(float(sharpe(np.expm1(r[cn][mask]))), 2),
                 "dd": round(max_dd(r[cn][mask]), 1)}
    o["trades"] = int(r["ent"][mask].sum())
    a, b = closes_first_last
    o["hold"] = round((b / a - 1) * 100, 1)
    return o


fut = {}
try:
    with gzip.open(SCR + r"\ann_fut.json.gz", "rt") as fh:
        fut = json.load(fh)
except FileNotFoundError:
    print("no futures file yet: sealed check on spot only")

out = {}
for sym in COINS:
    full = pd.read_parquet(rf"C:\Users\Xlythe\quantlab\backend\data\binance\{sym}_15m.parquet")
    S = Series(full)
    pre = S.day_ts < CUT
    res = {(vm, fd, sn): S.run(vm, fd, sn) for vm in VOLS for fd in FADES for sn in SIDES}
    W = windows(S.day_ts[pre])
    oos = (S.day_ts >= W[0][0]) & (S.day_ts < W[-1][1])
    y25 = (S.day_ts >= Y25) & pre
    coin = {"data_from": pd.Timestamp(S.day_ts[0], unit="s").strftime("%b %d, %Y"),
            "oos_from": pd.Timestamp(W[0][0], unit="s").strftime("%b %d, %Y"), "n_windows": len(W), "rows": {}}
    for vm in VOLS:
        for sn in SIDES:
            wf = {k: np.zeros(S.ndays) for k in list(COSTS) + ["ent"]}
            picks, win_pos = [], []
            for (a, b) in W:
                f, _ = pick_fade(res, vm, sn, S.day_ts < a)
                picks.append(int(f))
                m = (S.day_ts >= a) & (S.day_ts < b)
                for k in wf:
                    wf[k][m] = res[(vm, f, sn)][k][m]
                win_pos.append(bool(wf[PICK_COST][m].sum() > 0))
            final_fade, curve = pick_fade(res, vm, sn, pre)
            coin["rows"][f"vol{vm:g}_{sn}"] = {
                "picks": picks, "final_fade": int(final_fade), "pos_windows": f"{sum(win_pos)}/{len(win_pos)}",
                "trades_yr": round(float(wf["ent"][oos].sum() / oos.sum() * 365)),
                **{f"{cn}_sharpe": round(float(sharpe(np.expm1(wf[cn][oos]))), 2) for cn in COSTS},
                **{f"{cn}_ann": round(ann_ret(wf[cn][oos]), 1) for cn in COSTS},
                "fee_dd": round(max_dd(wf["fee"][oos]), 1),
                **{f"{cn}_2025": round(tot_ret(wf[cn][y25]), 1) for cn in COSTS},
                "fee_curve_pre_holdout": curve,
            }
    # the choice, made on walk-forward test results at real fees only (never the sealed period)
    best_key = max(coin["rows"], key=lambda k: np.nan_to_num(coin["rows"][k]["fee_sharpe"], nan=-9))
    bvm = float(best_key.split("_")[0][3:])
    bsn = best_key.split("_")[1]
    bfd = float(coin["rows"][best_key]["final_fade"])
    coin["choice"] = {"key": best_key, "vol": bvm, "sides": bsn, "fade": bfd}
    if sym in DECLARED:                                   # fixed from the research run BEFORE the sealed run
        coin["auto_choice"] = coin["choice"]
        bvm, bsn, bfd = DECLARED[sym]
        coin["choice"] = {"key": f"vol{bvm:g}_{bsn}", "vol": bvm, "sides": bsn, "fade": bfd, "declared": True}

    # ---- the ONE sealed-period run, settings fixed above ----
    sealed = {}
    post = S.day_ts >= CUT
    if post.sum() > 30 and not NO_SEALED:
        r = res[(bvm, bfd, bsn)]
        idx = np.where(S.t >= CUT)[0]
        sealed["spot"] = {"from": "Nov 06, 2025", "to": pd.Timestamp(S.t[-1], unit="s").strftime("%b %d, %Y"),
                          **period_stats(r, post, (S.close[idx[0]], S.close[-1]))}
    k = (fut.get("klines") or {}).get(sym)
    if k and not NO_SEALED:
        F = Series(pd.DataFrame(k, columns=["time", "open", "high", "low", "close", "volume"]))
        rf = F.run(bvm, bfd, bsn)
        fpost = F.day_ts >= CUT
        idx = np.where(F.t >= CUT)[0]
        sealed["futures"] = {"from": "Nov 06, 2025", "to": pd.Timestamp(F.t[-1], unit="s").strftime("%b %d, %Y"),
                             **period_stats(rf, fpost, (F.close[idx[0]], F.close[-1]))}
    coin["sealed"] = sealed
    coin["perp"] = (fut.get("perps") or {}).get(sym)
    out[sym] = coin

    print(f"\n=== {sym}  data from {coin['data_from']}, test windows from {coin['oos_from']} ({coin['n_windows']})")
    for key, r in coin["rows"].items():
        print(f"  {key:11s} fee Sharpe {r['fee_sharpe']:5.2f} ann {r['fee_ann']:7.1f}% dd {r['fee_dd']:6.1f}% "
              f"| zero {r['zero_sharpe']:5.2f} {r['zero_ann']:7.1f}% | demo {r['demo_sharpe']:5.2f} {r['demo_ann']:7.1f}% "
              f"| 2025 fee {r['fee_2025']:6.1f}% | win+ {r['pos_windows']} | tr/yr {r['trades_yr']} | picks {r['picks']} final {r['final_fade']}")
    print("  CHOICE:", coin["choice"])
    for src, s in sealed.items():
        print(f"  SEALED {src} {s['from']} - {s['to']}: fee {s['fee']['ret']}% (Sharpe {s['fee']['sharpe']}, dd {s['fee']['dd']}%) "
              f"| zero {s['zero']['ret']}% | demo {s['demo']['ret']}% | trades {s['trades']} | hold {s['hold']}%")

with open(OUT, "w") as fh:
    json.dump(out, fh, indent=1, default=float)
print("\nsaved", OUT)
