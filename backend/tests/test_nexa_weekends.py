"""Nexa skip_weekends: no new entries placed on Sat/Sun UTC; exits untouched; default off."""
import numpy as np
import pandas as pd

from services.strategies.nexa import NexaStrategy

FRI = 1762473600  # Fri Nov 07, 2025 00:00 UTC


def _df(bars=4 * 24 * 4):                    # 4 days of 15m bars: Fri..Mon
    t = FRI + 900 * np.arange(bars)
    c = np.full(bars, 100.0)
    return pd.DataFrame({"time": t, "open": c, "high": c, "low": c, "close": c, "volume": 1.0})


def _always_long(self, df):
    T = pd.Series(True, index=df.index)
    F = pd.Series(False, index=df.index)
    nan = pd.Series(np.nan, index=df.index)
    return T, F, nan, nan, nan


def _placed_on_weekend(df):
    return (pd.to_datetime(df["time"] + 900, unit="s").dt.dayofweek >= 5).to_numpy()


def test_default_off_keeps_weekend_entries(monkeypatch):
    monkeypatch.setattr(NexaStrategy, "_conditions", _always_long)
    df = _df()
    out = NexaStrategy({}).vectorized(df)
    assert out["cond_long"][_placed_on_weekend(df)].all()


def test_skip_weekends_blocks_only_entries(monkeypatch):
    monkeypatch.setattr(NexaStrategy, "_conditions", _always_long)
    df = _df()
    out = NexaStrategy({"skip_weekends": True}).vectorized(df)
    wk = _placed_on_weekend(df)
    assert not out["cond_long"][wk].any()
    assert not out["entry_long"][wk].any()
    assert out["cond_long"][~wk].all()
    # Friday 23:45 bar is acted on at Sat 00:00 -> blocked; Sunday 23:45 -> Monday -> allowed
    assert not out["cond_long"].iloc[95] and out["cond_long"].iloc[287]
    # exits still key off the raw opposite condition
    assert (out["bar_exit_short"] == True).all()  # noqa: E712


def test_on_candle_skips_weekend_entry(monkeypatch):
    monkeypatch.setattr(NexaStrategy, "_conditions", _always_long)
    s = NexaStrategy({"skip_weekends": True})
    s.warmup_bars = lambda: 2
    df = _df()
    state, first = {}, None
    for _, r in df.iterrows():
        sig = s.on_candle({**r.to_dict(), "isClosed": True}, state)
        if sig is not None:
            first = int(r["time"])
            break
    assert first is not None
    assert pd.to_datetime(first + 900, unit="s").dayofweek < 5
