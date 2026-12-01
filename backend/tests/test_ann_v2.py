"""
ANN Strategy v2 (Original), v2+ (Insights) and v3.

  - backtest (vectorized) and live (on_candle replay) signal on the SAME bars, for both
    strategies, every anchor, with and without the band, long-only;
  - the network equals sign(x) for |x| < 18% and turns around past ~18.13%;
  - band_k = 0 with the ANN signal reproduces the Original exactly;
  - the plain rule with fade_pct at the network's turnaround (18.133%) IS the network;
  - anchor_periods = 1 is the Original's anchor; > 1 is the mean of the last n periods;
  - a band only ever cuts flips;
  - v3 with the volume check off and fade at 18.133% IS the Original; the check only cuts flips.

Runs on a slice of the locally cached BTCUSDT 15m file; skipped if missing.
"""
from __future__ import annotations

import os

import numpy as np
import pandas as pd
import pytest

from services.strategies.ann_strategy_v2 import AnnStrategyV2, ann, prev_period_stats
from services.strategies.ann_strategy_v2_plus import AnnStrategyV2Plus, _bias, period_ref
from services.strategies.ann_strategy_v3 import AnnStrategyV3, prev_volume_avg

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "binance", "BTCUSDT_15m.parquet")
pytestmark = pytest.mark.skipif(not os.path.exists(DATA), reason="BTCUSDT 15m not cached")

CONFIGS = {
    "original 1D":        (AnnStrategyV2, {}),
    "original 4h":        (AnnStrategyV2, {"anchor": "240"}),
    "original 1W":        (AnnStrategyV2, {"anchor": "1W"}),
    "original long only": (AnnStrategyV2, {"sides": {"long": True, "short": False}}),
    "original short only":(AnnStrategyV2, {"sides": {"long": False, "short": True}}),
    "plus default":       (AnnStrategyV2Plus, {}),
    "plus ann signal":    (AnnStrategyV2Plus, {"signal": "ann"}),
    "plus no band":       (AnnStrategyV2Plus, {"band_k": 0.0}),
    "plus long only":     (AnnStrategyV2Plus, {"sides": {"long": True, "short": False}}),
    "plus short only 4h": (AnnStrategyV2Plus, {"anchor": "240", "sides": {"long": False, "short": True}}),
    "plus fade 3%":       (AnnStrategyV2Plus, {"fade_pct": 3.0, "band_k": 0.0}),
    "plus fade off":      (AnnStrategyV2Plus, {"fade_pct": 0.0}),
    "plus 3 days fade 4": (AnnStrategyV2Plus, {"anchor_periods": 3, "fade_pct": 4.0}),
    "plus 6x4h fade 2":   (AnnStrategyV2Plus, {"anchor": "240", "anchor_periods": 6, "fade_pct": 2.0}),
    "v3 default":         (AnnStrategyV3, {}),
    "v3 volume off":      (AnnStrategyV3, {"vol_mult": 0.0}),
    "v3 fade 3 vol 1.5":  (AnnStrategyV3, {"fade_pct": 3.0, "vol_mult": 1.5}),
    "v3 long only 4h":    (AnnStrategyV3, {"anchor": "240", "sides": {"long": True, "short": False}}),
}


@pytest.fixture(scope="module")
def df():
    d = pd.read_parquet(DATA)
    return d.iloc[-30_000:].reset_index(drop=True)     # ~10 months of 15m bars, starts mid-day


def _vectorized(df, cls, params):
    s = cls(params).vectorized(df)
    ev = []
    for col, side, kind in (("cond_long", "long", "entry"), ("cond_short", "short", "entry"),
                            ("bar_exit_long", "long", "exit"), ("bar_exit_short", "short", "exit")):
        ev += [(int(i), side, kind) for i in np.nonzero(s[col].to_numpy())[0]]
    return sorted(ev)


def _replay(df, cls, params):
    strat, state, ev = cls(params), {}, []
    for i, r in enumerate(df.itertuples(index=False)):
        sig = strat.on_candle({"time": int(r.time), "open": r.open, "high": r.high, "low": r.low,
                               "close": r.close, "volume": r.volume, "isClosed": True}, state)
        for s in (sig if isinstance(sig, list) else [sig] if sig else []):
            ev.append((i, s.side, s.kind))
    return sorted(ev)


@pytest.mark.parametrize("name", list(CONFIGS))
def test_backtest_and_live_signal_on_the_same_bars(df, name):
    cls, params = CONFIGS[name]
    want = _vectorized(df, cls, params)
    assert want, f"{name}: no signals at all — the test would prove nothing"
    assert _replay(df, cls, params) == want


def test_network_is_sign_of_x_below_18pct():
    x = np.linspace(-0.18, 0.18, 360_001)
    assert np.array_equal(np.sign(ann(x)), np.sign(x))
    assert ann(0.30) < 0 < ann(-0.30)          # turns around on extreme days
    assert ann(0.0) == 0.0


def test_plus_with_ann_signal_and_no_band_is_the_original(df):
    assert _vectorized(df, AnnStrategyV2Plus, {"signal": "ann", "band_k": 0.0}) == \
           _vectorized(df, AnnStrategyV2, {})


def test_band_cuts_flips(df):
    n = [len(_vectorized(df, AnnStrategyV2Plus, {"band_k": k})) for k in (0.0, 0.25, 0.5)]
    assert n[0] > n[1] > n[2] > 0


def test_no_signal_before_first_full_day(df):
    s = AnnStrategyV2(None).vectorized(df)
    first = np.nonzero(s["cond_long"].to_numpy() | s["cond_short"].to_numpy())[0][0]
    day = df["time"].to_numpy() // 86_400
    assert day[first] >= day[0] + 2            # day 0 is partial, day 1 is the first anchor


def _turnaround():
    """Where the network's sign flips for x > 0 (bisection; ~0.18133)."""
    lo, hi = 0.17, 0.19
    for _ in range(80):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if ann(mid) > 0 else (lo, mid)
    return lo


def test_rule_with_the_networks_fade_level_is_the_network():
    t = _turnaround()
    assert 0.1813 < t < 0.1814
    x = np.linspace(-3.0, 3.0, 600_001)
    x = x[np.abs(np.abs(x) - t) > 1e-9]
    zero = np.zeros_like(x)
    assert np.array_equal(_bias(x, zero, 0.0, "trend", t * 100), _bias(x, zero, 0.0, "ann", 0.0),
                          equal_nan=True)


def test_fade_flips_the_side_only_past_the_trigger():
    x = np.array([-0.30, -0.10, -0.02, 0.02, 0.10, 0.30])
    zero = np.zeros_like(x)
    assert list(_bias(x, zero, 0.0, "trend", 0.0)) == [-1, -1, -1, 1, 1, 1]      # always follow
    assert list(_bias(x, zero, 0.0, "trend", 10.0)) == [1, 1, -1, 1, -1, -1]     # fade at >= 10%
    assert list(_bias(x, zero, 0.0, "ann", 10.0)) == [1, -1, -1, 1, 1, -1]       # ann ignores fade_pct


def test_one_anchor_period_is_the_originals_anchor(df):
    for anchor in ("240", "1D", "1W"):
        ref, rng = period_ref(df, anchor, 1)
        o4, r = prev_period_stats(df, anchor)
        assert np.array_equal(ref, o4, equal_nan=True) and np.array_equal(rng, r, equal_nan=True)


def test_anchor_periods_average_the_last_n_full_days(df):
    ref, _ = period_ref(df, "1D", 3)
    day = df["time"].to_numpy() // 86_400
    g = df.assign(day=day).groupby("day").agg(o=("open", "first"), h=("high", "max"),
                                              l=("low", "min"), c=("close", "last"))
    o4 = (g.o + g.h + g.l + g.c) / 4
    for i in (5_000, 17_321, len(df) - 1):
        d = day[i]
        assert ref[i] == pytest.approx(o4.loc[[d - 3, d - 2, d - 1]].mean(), rel=1e-12)
    first = np.nonzero(~np.isnan(ref))[0][0]
    assert day[first] == day[0] + 4            # day 0 partial, days 1-3 complete → day 4 first


def test_default_plus_matches_the_original_without_band(df):
    """fade 18 vs the network's 18.133 differ only on bars between the two levels."""
    assert _vectorized(df, AnnStrategyV2Plus, {"band_k": 0.0}) == _vectorized(df, AnnStrategyV2, {})


def test_v3_without_volume_check_is_the_original(df):
    assert _vectorized(df, AnnStrategyV3, {"vol_mult": 0.0, "fade_pct": _turnaround() * 100}) ==            _vectorized(df, AnnStrategyV2, {})


def test_v3_volume_check_only_cuts_flips(df):
    n = [len(_vectorized(df, AnnStrategyV3, {"vol_mult": m})) for m in (0.0, 1.0, 2.0)]
    assert n[0] > n[1] > n[2] > 0


def test_v3_volume_average_is_the_previous_96_bars(df):
    vol = df["volume"].to_numpy(dtype=float)
    avg = prev_volume_avg(vol)
    assert np.isnan(avg[:96]).all()
    for i in (96, 5_000, len(df) - 1):
        assert avg[i] == pytest.approx(vol[i - 96:i].mean(), rel=1e-12)
