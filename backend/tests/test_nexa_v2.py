"""Nexa V2: live (on_candle replay) trades on the same bars as the backtest engine,
for every built-in preset and with shorts on; defaults are long only."""
import numpy as np
import pandas as pd
import pytest

from services import backtest_engine
from services.strategies.nexa_v2 import NexaV2Strategy

ZERO = {"fee_pct": 0, "fee_flat": 0, "slippage_bps": 0, "futures_commission": 0}
STEP = 3600
START = 300          # bars before this only warm up (no entries on either side)


@pytest.fixture(scope="module")
def df():
    rng = np.random.default_rng(7)
    n = 3000
    t = 1700006400 + STEP * np.arange(n)              # Wed Nov 15, 2023 00:00 UTC
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.006, n)) + 0.3 * np.sin(np.arange(n) / 300))
    op = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.001, n))
    hi = np.maximum(op, close) * (1 + np.abs(rng.normal(0, 0.002, n)))
    lo = np.minimum(op, close) * (1 - np.abs(rng.normal(0, 0.002, n)))
    vol = rng.lognormal(0, 0.5, n)
    return pd.DataFrame({"time": t, "open": op, "high": hi, "low": lo, "close": close, "volume": vol})


def _engine_events(df, params):
    r = backtest_engine.run("nexa_v2", "BTCUSDT", "1h", df=df, params=params, risk_overrides=ZERO,
                            broker="binance", trade_start_time=int(df.time.iloc[START]), stats_only=True)
    ev = []
    for tr in r["trades"]:
        ev += [(tr["entry_time"], tr["side"], "entry"), (tr["exit_time"], tr["side"], "exit")]
    last = int(df.time.iloc[-1])
    return sorted(e for e in ev if e[0] <= last and not (e[2] == "exit" and e[0] == last))


def _live_events(df, params):
    s = NexaV2Strategy(params)
    state, ev = {}, []
    for i, r in enumerate(df.itertuples(index=False)):
        sig = s.on_candle({"time": int(r.time), "open": r.open, "high": r.high, "low": r.low,
                           "close": r.close, "volume": r.volume, "isClosed": True}, state)
        if i < START:
            s.reset_position(state)      # mirror the engine's warm-up mask
            continue
        for x in ([] if sig is None else sig if isinstance(sig, list) else [sig]):
            ev.append((int(r.time) + STEP, x.side, x.kind))   # acted on at the next bar's open
    last = int(df.time.iloc[-1])
    return sorted(e for e in ev if e[0] < last + STEP and e[0] <= last)


CASES = {name: p for name, p in NexaV2Strategy.PRESETS.items()}
CASES["4 · Trend (short window for the test)"] = {"trend_filter": True, "trend_days": 20}
CASES["shorts on, guarded"] = {"sides": {"long": True, "short": True}, "atr_stop": True, "atr_mult": 2.0}
CASES["shorts on, slow exit, weekends off"] = {"sides": {"long": True, "short": True},
                                               "exit_mode": "opposite", "skip_weekends": True}


@pytest.mark.parametrize("name", list(CASES))
def test_live_matches_backtest(df, name):
    params = CASES[name]
    if params.get("trend_filter") and params.get("trend_days", 200) > 60:
        params = {**params, "trend_days": 20}        # 3,000 1h bars = 125 days of data
    eng, live = _engine_events(df, params), _live_events(df, params)
    assert len(eng) >= 10, "test data should produce trades"
    assert eng == live


def test_defaults_long_only(df):
    s = NexaV2Strategy({})
    assert s.p["sides"] == {"long": True, "short": False}
    out = s.vectorized(df)
    assert not out["cond_short"].any() and out["cond_long"].any()


def test_stop_only_adds_exits(df):
    base = NexaV2Strategy({}).vectorized(df)
    guarded = NexaV2Strategy({"atr_stop": True, "atr_mult": 1.0}).vectorized(df)
    assert (base["cond_long"] == guarded["cond_long"]).all()
    assert "atr" in guarded.columns and "atr" not in base.columns


def test_trend_filter_is_causal(df):
    """Changing future bars must not change today's trend level."""
    p = {"trend_filter": True, "trend_days": 20}
    a = NexaV2Strategy(p).vectorized(df)["trend_level"]
    cut = 2000
    b = NexaV2Strategy(p).vectorized(df.iloc[:cut].copy())["trend_level"]
    assert np.allclose(a.iloc[:cut].fillna(-1), b.fillna(-1))
