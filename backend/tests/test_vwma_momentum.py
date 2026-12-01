"""
VWMA Momentum (and its Crypto preset): live on_candle sends the same actions on the same
bars as the backtest engine trades.

The engine reads cond_* / bar_exit_* each bar: exits first, then an entry or one more
tranche while the side holds fewer than `pyramiding`. The replay must match that,
including same-bar flips and stacked adds (both were missing live before Nov 30, 2026).

Runs on a slice of the locally cached BTCUSDT 15m file; skipped if missing.
"""
from __future__ import annotations

import os

import pandas as pd
import pytest

from services.strategies.vwma_momentum import VwmaMomentumStrategy
from services.strategies.vwma_momentum_crypto import VwmaMomentumCryptoStrategy

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "binance", "BTCUSDT_15m.parquet")
pytestmark = pytest.mark.skipif(not os.path.exists(DATA), reason="BTCUSDT 15m not cached")

CONFIGS = {
    "default":          (VwmaMomentumStrategy, {}),
    "pyramiding 3":     (VwmaMomentumStrategy, {"pyramiding": 3}),
    "24/7":             (VwmaMomentumStrategy, {"trade_24_7": True}),
    "filters off":      (VwmaMomentumStrategy, {"use_rsi_filter": False, "use_volume_filter": False,
                                                "trade_24_7": True, "pyramiding": 2}),
    "long only":        (VwmaMomentumStrategy, {"sides": {"long": True, "short": False}}),
    "short only":       (VwmaMomentumStrategy, {"sides": {"long": False, "short": True}}),
    "crypto preset":    (VwmaMomentumCryptoStrategy, {}),
    "crypto pyr 3":     (VwmaMomentumCryptoStrategy, {"pyramiding": 3}),
}


@pytest.fixture(scope="module")
def df():
    return pd.read_parquet(DATA).iloc[-4_000:].reset_index(drop=True)


def _engine(df, cls, params):
    """The engine's position logic over the strategy's per-bar columns, from the bar the
    live buffer is full (live can't signal earlier)."""
    s = cls(params)
    o = s.vectorized(df)
    cl, cs = o["cond_long"].to_numpy(), o["cond_short"].to_numpy()
    xl, xs = o["bar_exit_long"].to_numpy(), o["bar_exit_short"].to_numpy()
    cap, start = max(1, int(s.p["pyramiding"])), s.warmup_bars() - 1
    L = S = 0
    ev = []
    for t in range(start, len(df)):
        if L and xl[t]:
            ev.append((t, "long", "exit")); L = 0
        if S and xs[t]:
            ev.append((t, "short", "exit")); S = 0
        if cl[t] and L < cap:
            ev.append((t, "long", "entry")); L += 1
        if cs[t] and S < cap:
            ev.append((t, "short", "entry")); S += 1
    return ev


def _replay(df, cls, params):
    strat, state, ev = cls(params), {}, []
    for i, r in enumerate(df.itertuples(index=False)):
        sig = strat.on_candle({"time": int(r.time), "open": r.open, "high": r.high, "low": r.low,
                               "close": r.close, "volume": r.volume, "isClosed": True}, state)
        for s in (sig if isinstance(sig, list) else [sig] if sig else []):
            ev.append((i, s.side, s.kind))
    return ev


@pytest.mark.parametrize("name", list(CONFIGS))
def test_live_matches_engine(df, name):
    cls, params = CONFIGS[name]
    bt, live = _engine(df, cls, params), _replay(df, cls, params)
    assert len(bt) > 10
    assert live == bt


def test_flip_and_stack_happen(df):
    """The two behaviours the fix added really occur on this data."""
    live = _replay(df, VwmaMomentumStrategy, {"pyramiding": 3, "trade_24_7": True})
    by_bar = {}
    for i, side, kind in live:
        by_bar.setdefault(i, []).append((side, kind))
    assert any(len(v) == 2 for v in by_bar.values())                       # same-bar flip
    entries = [(i, side) for i, side, kind in live if kind == "entry"]
    assert any(b[0] == a[0] + 1 and b[1] == a[1] for a, b in zip(entries, entries[1:]))  # stacked add


def test_reset_position_clears_tranches():
    s, state = VwmaMomentumStrategy({}), {"pos": 1, "count": 3}
    s.reset_position(state)
    assert state["pos"] == 0 and state["count"] == 0
