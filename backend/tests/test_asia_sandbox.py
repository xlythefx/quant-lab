"""
ICT Asia Range Breakout (Sandbox) — direction, regime filter and box stop.

  - backtest (vectorized) and live (on_candle replay) signal on the SAME bars
    for every combination of the new settings;
  - short is the exact mirror of long (flip the chart upside down);
  - the box stop actually fires, and only when it is switched on.

Runs on a slice of the locally cached LINKUSDT 15m file; skipped if missing.
"""
from __future__ import annotations

import os

import numpy as np
import pandas as pd
import pytest

from services.strategies.asia_range_breakout_sandbox import AsiaRangeBreakoutSandboxStrategy as Strat

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "binance", "LINKUSDT_15m.parquet")
pytestmark = pytest.mark.skipif(not os.path.exists(DATA), reason="LINKUSDT 15m not cached")

BOTH = {"sides": {"long": True, "short": True}}
CONFIGS = {
    "default (long)": {},
    "short only": {"sides": {"long": False, "short": True}},
    "both": BOTH,
    "box stop": {**BOTH, "use_box_stop": True, "box_stop_mult": 0.3},
    "regime adx": {**BOTH, "use_regime": True, "regime_method": "adx", "regime_adx_threshold": 25.0},
    "regime five": {**BOTH, "use_regime": True, "regime_method": "five"},
    "everything": {**BOTH, "use_box_stop": True, "box_stop_mult": 0.5,
                   "use_regime": True, "regime_method": "five"},
    "days: Mon off, Sat on": {"trade_mon": False, "trade_sat": True},
}


@pytest.fixture(scope="module")
def df():
    d = pd.read_parquet(DATA)
    return d.iloc[-12_000:].reset_index(drop=True)    # ~4 months of 15m bars


def _vectorized(df, params):
    s = Strat(params).vectorized(df)
    ev = []
    for col, side, kind in (("cond_long", "long", "entry"), ("cond_short", "short", "entry"),
                            ("bar_exit_long", "long", "exit"), ("bar_exit_short", "short", "exit")):
        ev += [(int(i), side, kind) for i in np.nonzero(s[col].to_numpy())[0]]
    return sorted(ev)


def _replay(df, params):
    strat, state, ev = Strat(params), {}, []
    for i, r in enumerate(df.itertuples(index=False)):
        sig = strat.on_candle({"time": int(r.time), "open": r.open, "high": r.high, "low": r.low,
                               "close": r.close, "volume": r.volume, "isClosed": True}, state)
        if sig:
            ev.append((i, sig.side, sig.kind))
    return sorted(ev)


@pytest.mark.parametrize("name", list(CONFIGS))
def test_backtest_and_live_signal_on_the_same_bars(df, name):
    want = _vectorized(df, CONFIGS[name])
    got = _replay(df, CONFIGS[name])
    assert want, f"{name}: no signals at all — the test would prove nothing"
    assert got == want


def test_short_is_the_mirror_of_long(df):
    # Flip the chart upside down: highs become lows. Every long sweep becomes a
    # short sweep on the same bar.
    m = 2 * float(df["high"].max())
    flipped = df.copy()
    flipped["high"], flipped["low"] = m - df["low"], m - df["high"]
    flipped["open"], flipped["close"] = m - df["open"], m - df["close"]
    longs = [(i, k) for i, s, k in _vectorized(df, {}) if s == "long"]
    shorts = [(i, k) for i, s, k in _vectorized(flipped, {"sides": {"long": False, "short": True}})]
    assert longs and shorts == longs


def test_box_stop_only_fires_when_on(df):
    off = Strat({**BOTH, "box_stop_mult": 0.3}).vectorized(df)
    on = Strat({**BOTH, "use_box_stop": True, "box_stop_mult": 0.3}).vectorized(df)
    assert off["box_stop_disp"].isna().all()
    assert on["box_stop_disp"].notna().any()
    # A tight stop must cut at least one trade short somewhere in 4 months.
    exits = lambda s: np.nonzero((s["bar_exit_long"] | s["bar_exit_short"]).to_numpy())[0].tolist()
    assert exits(on) != exits(off)


def test_regime_filter_only_removes_entries(df):
    entries = lambda p: set(np.nonzero((Strat(p).vectorized(df)[["cond_long", "cond_short"]]
                                        .any(axis=1)).to_numpy())[0])
    free = entries(BOTH)
    gated = entries({**BOTH, "use_regime": True, "regime_method": "adx", "regime_adx_threshold": 25.0})
    assert gated and len(gated) < len(free)


# ---------------------------------------------------------------------------
# TradingView parity — pine/asia_range_breakout_sandbox.pine
# ---------------------------------------------------------------------------

PINE = os.path.join(os.path.dirname(DATA), "..", "..", "..", "pine", "asia_range_breakout_sandbox.pine")


def _pine_port(df, asia=(0, 120), entry=(180, 540), brk=0.0, stop_bars=20, cutoff_h=20,
               days_on=(True, True, True, True, True, False, False)):
    """Line-by-line transliteration of the Pine (sessions in minutes, [start, end) UTC;
    days_on is Mon..Sun). Returns (entry bars, exit bars)."""
    t = df["time"].to_numpy(np.int64)
    hi, lo, cl = (df[c].to_numpy(float) for c in ("high", "low", "close"))
    ents, exits = [], []
    cur_day, box_hi, box_lo, long_dead, done = -1, None, None, False, False
    pos, held, ebh, ebl, deadline = 0, 0, None, None, 0
    for i in range(len(t)):
        tod = (t[i] % 86400) // 60
        in_asia, in_entry = asia[0] <= tod < asia[1], entry[0] <= tod < entry[1]
        day_ok = days_on[(t[i] // 86400 + 3) % 7]
        if t[i] // 86400 != cur_day:
            cur_day, box_hi, box_lo, long_dead, done = t[i] // 86400, None, None, False, False
        if in_asia:
            box_hi = hi[i] if box_hi is None else max(box_hi, hi[i])
            box_lo = lo[i] if box_lo is None else min(box_lo, lo[i])
        if pos != 0:
            held += 1
            if cl[i] >= ebh or (held >= stop_bars and cl[i] <= ebl) or t[i] >= deadline:
                exits.append(i)
                pos = 0
            continue
        box_ok = box_hi is not None and box_lo is not None and box_hi > box_lo
        if day_ok and not done and not long_dead and box_ok and not in_asia and in_entry:
            if lo[i] < box_lo - brk * (box_hi - box_lo) and cl[i] > box_lo:
                ents.append(i)
                pos, held, ebh, ebl, done = 1, 0, box_hi, box_lo, True
                dl = (t[i] // 86400) * 86400 + cutoff_h * 3600
                deadline = dl if dl > t[i] else dl + 86400
            elif cl[i] <= box_lo:
                long_dead = True
    return ents, exits


def _hm(m):
    return f"{m // 60:02d}:{m % 60:02d}"


PINE_CASES = {
    "pine defaults": ({}, {}),
    "Mon off, Sat on": ({"trade_mon": False, "trade_sat": True},
                        {"days_on": (False, True, True, True, True, True, False)}),
    "old defaults (box 00-04, entry 04-09, stop 5)": (
        {"asia_session": {"asia": {"enabled": True, "start": "00:00", "end": "04:00"}},
         "entry_session": {"entry": {"enabled": True, "start": "04:00", "end": "09:00"}},
         "stop_after_bars": 5},
        {"asia": (0, 240), "entry": (240, 540), "stop_bars": 5}),
}


@pytest.mark.parametrize("name", list(PINE_CASES))
def test_matches_the_tradingview_pine_bar_for_bar(df, name):
    params, pine_kw = PINE_CASES[name]
    s = Strat(params).vectorized(df)
    want = _pine_port(df, **pine_kw)
    got = (np.nonzero(s["cond_long"].to_numpy())[0].tolist(),
           np.nonzero(s["bar_exit_long"].to_numpy())[0].tolist())
    assert want[0], f"{name}: no entries — the test would prove nothing"
    assert got == want


def test_day_switch_blocks_entries_on_that_day_only(df):
    s = Strat({"trade_wed": False}).vectorized(df)
    days = (df["time"].to_numpy(np.int64)[s["cond_long"].to_numpy()] // 86400 + 3) % 7
    assert len(days) and 2 not in days and 5 not in days and 6 not in days     # Wed, Sat, Sun


@pytest.mark.skipif(not os.path.exists(PINE), reason="pine file not found")
def test_defaults_are_the_pine_defaults():
    """The Python defaults are read off the Pine's input() calls, so the two can't drift."""
    import re
    src = open(PINE, encoding="utf-8").read()
    sess = dict(re.findall(r'(\w+)\s*=\s*input\.session\("(\d{4}-\d{4})"', src))
    ints = {k: int(v) for k, v in re.findall(r'(\w+)\s*=\s*input\.int\((\d+)', src)}
    floats = {k: float(v) for k, v in re.findall(r'(\w+)\s*=\s*input\.float\(([\d.]+)', src)}
    bools = {k: v == "true" for k, v in re.findall(r'(trade\w{3})\s*=\s*input\.bool\((true|false)', src)}
    p = Strat().p

    def as_pine(cfg):
        (w,) = cfg.values()
        return w["start"].replace(":", "") + "-" + w["end"].replace(":", "")

    assert as_pine(p["asia_session"]) == sess["asiaSess"]
    assert as_pine(p["entry_session"]) == sess["entrySess"]
    assert p["stop_after_bars"] == ints["stopBars"]
    assert p["force_exit_hour_utc"] == ints["cutoffH"]
    assert p["break_depth"] == floats["brkDepth"]
    for day in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"):
        assert p[f"trade_{day.lower()}"] == bools[f"trade{day}"], day
    # The Pine is long-only with no regime filter and no box stop.
    assert p["sides"] == {"long": True, "short": False}
    assert not p["use_regime"] and not p["use_box_stop"]
