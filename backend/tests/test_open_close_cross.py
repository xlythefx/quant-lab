"""
Open Close Cross R5.1.

  - backtest (vectorized, honest mode) and live (on_candle replay) signal on the SAME bars,
    for every MA type, with delay, mult 1 and one-sided;
  - honest mode is causal: cutting the data at bar k never changes the lines before k;
  - Pine mode is NOT causal with mult > 1 (the look-ahead the TradingView backtest has),
    and equals honest mode when mult = 1;
  - the moving averages match their textbook definitions.

Runs on a slice of the locally cached BTCUSDT 15m file; skipped if missing.
"""
from __future__ import annotations

import os

import numpy as np
import pandas as pd
import pytest

from services.strategies.open_close_cross import OpenCloseCross, ma, occ_lines

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "binance", "BTCUSDT_15m.parquet")
pytestmark = pytest.mark.skipif(not os.path.exists(DATA), reason="BTCUSDT 15m not cached")

CONFIGS = {f"default {k}": {"ma_type": k} for k in
           ["SMMA", "SMA", "EMA", "DEMA", "TEMA", "WMA", "VWMA", "HullMA", "LSMA", "ALMA", "SSMA", "TMA"]}
CONFIGS.update({
    "delay 1":        {"delay": 1},
    "vwma delay 1":   {"ma_type": "VWMA", "delay": 1},
    "mult 1":         {"mult": 1},
    "mult 4 ema 12":  {"mult": 4, "ma_type": "EMA", "ma_len": 12},
    "long only":      {"sides": {"long": True, "short": False}},
    "short only":     {"sides": {"long": False, "short": True}},
})


@pytest.fixture(scope="module")
def df():
    d = pd.read_parquet(DATA)
    return d.iloc[-2_500:].reset_index(drop=True)      # starts mid-day, mid bigger-bar


def _vectorized(df, params):
    s = OpenCloseCross(params).vectorized(df)
    ev = []
    for col, side, kind in (("cond_long", "long", "entry"), ("cond_short", "short", "entry"),
                            ("bar_exit_long", "long", "exit"), ("bar_exit_short", "short", "exit")):
        ev += [(int(i), side, kind) for i in np.nonzero(s[col].to_numpy())[0]]
    return sorted(ev)


def _replay(df, params):
    strat, state, ev = OpenCloseCross(params), {}, []
    for i, r in enumerate(df.itertuples(index=False)):
        sig = strat.on_candle({"time": int(r.time), "open": r.open, "high": r.high, "low": r.low,
                               "close": r.close, "volume": r.volume, "isClosed": True}, state)
        for s in (sig if isinstance(sig, list) else [sig] if sig else []):
            ev.append((i, s.side, s.kind))
    return sorted(ev)


@pytest.mark.parametrize("name", list(CONFIGS))
def test_backtest_and_live_signal_on_the_same_bars(df, name):
    bt, live = _vectorized(df, CONFIGS[name]), _replay(df, CONFIGS[name])
    assert len(bt) > 10
    assert bt == live


@pytest.mark.parametrize("ma_type", ["SMMA", "VWMA", "HullMA"])
def test_honest_mode_is_causal(df, ma_type):
    p = OpenCloseCross({"ma_type": ma_type}).p
    cs, os_ = occ_lines(df, p, "live")
    for k in (700, 1001, 1702):                       # cut inside a bigger bar
        c2, o2 = occ_lines(df.iloc[:k], p, "live")
        np.testing.assert_allclose(c2, cs[:k], rtol=1e-10, equal_nan=True)
        np.testing.assert_allclose(o2, os_[:k], rtol=1e-10, equal_nan=True)


def test_pine_mode_looks_ahead(df):
    p = OpenCloseCross({}).p
    cs, _ = occ_lines(df, p, "pine")
    t = df["time"].to_numpy()
    k = next(k for k in range(700, 800) if t[k] % 2700)   # a cut that splits a 45m bar
    c2, _ = occ_lines(df.iloc[:k], p, "pine")
    assert abs(c2[-1] - cs[k - 1]) > 1e-9             # the past changed when the future was cut


def test_mult_1_pine_equals_honest(df):
    p = OpenCloseCross({"mult": 1}).p
    np.testing.assert_array_equal(occ_lines(df, p, "pine")[0], occ_lines(df, p, "live")[0])


def test_moving_averages_textbook():
    x = np.arange(1.0, 31.0)
    v = np.ones(30)
    n = 5
    assert ma("SMA", x, v, n, 6, 0.85)[-1] == pytest.approx(x[-5:].mean())
    assert ma("WMA", x, v, n, 6, 0.85)[-1] == pytest.approx((x[-5:] * np.arange(1, 6)).sum() / 15)
    assert ma("VWMA", x, v, n, 6, 0.85)[-1] == pytest.approx(x[-5:].mean())
    # A straight line: the least-squares fit is the line itself, read `offset` bars back.
    assert ma("LSMA", x, v, n, 2, 0.85)[-1] == pytest.approx(x[-3])
    assert ma("LSMA", x, v, n, 0, 0.85)[-1] == pytest.approx(x[-1])
    # SMMA = Wilder's RMA: seed SMA of the first 5, then (prev*4 + x)/5.
    r = x[:5].mean()
    for xi in x[5:]:
        r = (r * 4 + xi) / 5
    assert ma("SMMA", x, v, n, 6, 0.85)[-1] == pytest.approx(r)
