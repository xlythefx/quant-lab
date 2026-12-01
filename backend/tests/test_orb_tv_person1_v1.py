"""
ORB Strategy (TV) Person 1 V1.

Hand-built days (5m bars, New York clock) check each rule exactly:
  - breakout + retest -> long at the retest bar; target / stop / gap / day-end exits;
  - stop wins when one bar touches both stop and target (worst case);
  - a failed retest (close back inside the box) cancels the setup;
  - one trade per day; weekends never trade; the box follows New York daylight saving;
  - the other two entry modes fire on the bars the indicator would label.
On cached BTCUSDT data (skipped if missing):
  - NO LOOK-AHEAD: cutting the data at bar k never changes any decision before k;
  - backtest (vectorized) and live (on_candle replay) decide on the SAME bars;
  - at most one entry per New York day, always inside the trade window.
"""
from __future__ import annotations

import os
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from services.strategies.orb_tv_person1_v1 import OrbTvPerson1V1

NY = ZoneInfo("America/New_York")
ENGINE_COLS = ["cond_long", "cond_short", "bar_exit_long", "bar_exit_short",
               "exit_fill_long", "exit_fill_short"]

# Box 09:30-09:45 NY (three 5m bars): high 101, low 99, height 2.
RANGE = {"09:30": (100, 101, 99, 100), "09:35": (100, 101, 99, 100), "09:40": (100, 101, 99, 100)}
# 3-bar breakout above 101 (09:45-09:55), then the retest at 10:00 (dips to 100.9, closes 101.4).
BREAK_RETEST = {
    "09:45": (100, 101.6, 100, 101.5),
    "09:50": (101.5, 102, 101.2, 101.8),
    "09:55": (101.8, 102.2, 101.3, 102.0),
    "10:00": (102, 102, 100.9, 101.4),
}


def _day(date_str: str, bars: dict, step: int = 5) -> pd.DataFrame:
    """5m bars 09:00-16:30 New York; every bar not in `bars` is flat at 100 (inside the box)."""
    rows = []
    t = pd.Timestamp(f"{date_str} 09:00", tz=NY)
    end = pd.Timestamp(f"{date_str} 16:30", tz=NY)
    while t <= end:
        o, h, l, c = bars.get(t.strftime("%H:%M"), (100, 100, 100, 100))
        rows.append({"time": int(t.timestamp()), "open": float(o), "high": float(h),
                     "low": float(l), "close": float(c), "volume": 1.0})
        t += pd.Timedelta(minutes=step)
    return pd.DataFrame(rows)


def _at(df: pd.DataFrame, hhmm: str) -> int:
    ny = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert(NY).dt.strftime("%H:%M")
    return int(np.nonzero((ny == hhmm).to_numpy())[0][0])


def _run(df, **params):
    return OrbTvPerson1V1(params).vectorized(df)


def _true(s, col):
    return list(np.nonzero(s[col].to_numpy())[0])


# ---------------------------------------------------------------- hand-built days
def test_retest_long_exits_at_target():
    df = _day("2026-07-15", {**RANGE, **BREAK_RETEST, "10:30": (101, 103.5, 100.5, 103)})
    s = _run(df)
    assert _true(s, "cond_long") == [_at(df, "10:00")]           # signal at the retest close
    assert _true(s, "entry_long") == [_at(df, "10:05")]          # filled at the next open
    assert _true(s, "bar_exit_long") == [_at(df, "10:30")]
    assert s["exit_fill_long"].iloc[_at(df, "10:30")] == 103.0   # 101 + 1.0 x box height 2
    assert not s["cond_short"].any()
    i = _at(df, "09:45")
    assert np.isnan(s["orb_high_disp"].iloc[i - 1])              # no box while it forms
    assert (s["orb_high_disp"].iloc[i], s["orb_low_disp"].iloc[i]) == (101.0, 99.0)


def test_stop_wins_when_one_bar_touches_both():
    df = _day("2026-07-15", {**RANGE, **BREAK_RETEST, "10:30": (101, 103.5, 98.5, 100)})
    s = _run(df)
    assert _true(s, "bar_exit_long") == [_at(df, "10:30")]
    assert s["exit_fill_long"].iloc[_at(df, "10:30")] == 99.0    # the stop, not the target


def test_gap_through_the_stop_fills_at_the_open():
    df = _day("2026-07-15", {**RANGE, **BREAK_RETEST, "10:30": (98, 98.5, 97.5, 98)})
    s = _run(df)
    assert s["exit_fill_long"].iloc[_at(df, "10:30")] == 98.0    # worse than the 99 stop


def test_day_end_close_out_uses_the_clock():
    df = _day("2026-07-15", {**RANGE, **BREAK_RETEST})
    s = _run(df)
    i = _at(df, "15:55")                                         # last bar that starts before 16:00
    assert _true(s, "bar_exit_long") == [i]
    assert np.isnan(s["exit_fill_long"].iloc[i])                 # -> the 16:00 bar's open


def test_half_day_closes_at_the_first_bar_past_the_close_out():
    df = _day("2026-07-15", {**RANGE, **BREAK_RETEST})
    early = df[df["time"] < int(pd.Timestamp("2026-07-15 13:15", tz=NY).timestamp())]
    reopen = int(pd.Timestamp("2026-07-15 18:00", tz=NY).timestamp())
    late = pd.DataFrame([{"time": reopen + k * 300, "open": 100.5, "high": 100.5, "low": 100.5,
                          "close": 100.5, "volume": 1.0} for k in range(3)])
    late.loc[0, ["high", "low"]] = [103.5, 98.5]        # reopen bar touches target AND stop
    df = pd.concat([early, late], ignore_index=True)    # market shut 13:15-18:00
    s = _run(df)
    i = len(early)                                      # the 18:00 reopen bar
    assert _true(s, "bar_exit_long") == [i]
    assert s["exit_fill_long"].iloc[i] == 100.5         # its open: neither the stop nor the target


def test_mid_stop():
    df = _day("2026-07-15", {**RANGE, **BREAK_RETEST})
    s = _run(df, stop_at="mid")
    i = _at(df, "10:05")                                         # flat 100 bar touches the 100 midpoint
    assert _true(s, "bar_exit_long") == [i]
    assert s["exit_fill_long"].iloc[i] == 100.0


def test_short_mirror():
    bars = {**RANGE,
            "09:45": (100, 100, 98.4, 98.5),
            "09:50": (98.5, 98.8, 98.0, 98.2),
            "09:55": (98.2, 98.7, 97.8, 98.0),
            "10:00": (98, 99.1, 98, 98.6),
            "10:30": (99, 99.5, 96.5, 97)}
    df = _day("2026-07-15", bars)
    s = _run(df)
    assert _true(s, "cond_short") == [_at(df, "10:00")]
    assert _true(s, "bar_exit_short") == [_at(df, "10:30")]
    assert s["exit_fill_short"].iloc[_at(df, "10:30")] == 97.0   # 99 - 1.0 x 2
    assert not s["cond_long"].any()


def test_failed_retest_cancels_the_setup():
    bars = {**RANGE, **{k: v for k, v in BREAK_RETEST.items() if k != "10:00"},
            "10:00": (102, 102, 100.5, 100.8),      # closes back inside -> "Failed Retest"
            "10:05": (100.8, 101.6, 100.8, 101.5),  # back above, but no new 3-bar breakout
            "10:10": (101.5, 101.5, 100.9, 101.2)}  # retest-shaped bar: must NOT trade
    df = _day("2026-07-15", bars)
    assert not _run(df)["cond_long"].any()


def test_one_trade_per_day():
    second = {"11:00": (100, 101.6, 100, 101.5), "11:05": (101.5, 102, 101.2, 101.8),
              "11:10": (101.8, 102.2, 101.3, 102.0), "11:15": (102, 102, 100.9, 101.4)}
    df = _day("2026-07-15", {**RANGE, **BREAK_RETEST, "10:30": (101, 101, 98.5, 99), **second})
    s = _run(df)
    assert _true(s, "bar_exit_long") == [_at(df, "10:30")]       # stopped out
    assert _true(s, "cond_long") == [_at(df, "10:00")]           # the 11:15 retest is ignored


def test_other_entry_modes():
    df = _day("2026-07-15", {**RANGE, **BREAK_RETEST})
    assert _true(_run(df, entry_mode="breakout"), "cond_long") == [_at(df, "09:55")]
    assert _true(_run(df, entry_mode="cross"), "cond_long") == [_at(df, "09:45")]


def test_box_follows_new_york_daylight_saving():
    for date_str, utc_hour in (("2026-07-15", 13), ("2026-01-14", 14)):   # EDT vs EST
        df = _day(date_str, {**RANGE, **BREAK_RETEST})
        s = _run(df)
        first = int(np.nonzero(s["orb_high_disp"].notna().to_numpy())[0][0])
        ts = pd.Timestamp(int(df["time"].iloc[first]), unit="s", tz="UTC")
        assert (ts.hour, ts.minute) == (utc_hour, 45)
        assert s["cond_long"].sum() == 1


def test_weekends_never_trade():
    df = _day("2026-07-18", {**RANGE, **BREAK_RETEST})          # a Saturday
    assert pd.Timestamp("2026-07-18").dayofweek == 5
    s = _run(df)
    assert not s["cond_long"].any() and s["orb_high_disp"].isna().all()


# ---------------------------------------------------------------- real data
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "binance")
FILES = {"15m": ("BTCUSDT_15m.parquet", 8_000), "5m": ("BTCUSDT_5m.parquet", 12_000)}
CONFIGS = {
    "default": {},
    "breakout": {"entry_mode": "breakout"},
    "cross": {"entry_mode": "cross"},
    "mid stop, PT 50%": {"stop_at": "mid", "target_mult": 0.5},
    "no target": {"target_mult": 0.0},
    "long only": {"sides": {"long": True, "short": False}},
    "Berlin 09:00, 30 min, flat 12:00": {"timezone": "Europe/Berlin", "open_hour": 9,
                                         "open_minute": 0, "range_minutes": 30,
                                         "flat_hour": 12},
}


def _load(tf):
    name, rows = FILES[tf]
    path = os.path.join(DATA_DIR, name)
    if not os.path.exists(path):
        pytest.skip(f"{name} not cached")
    return pd.read_parquet(path).iloc[-rows:].reset_index(drop=True)


def _replay(df, params):
    strat, state, ev = OrbTvPerson1V1(params), {}, []
    for i, r in enumerate(df.itertuples(index=False)):
        sig = strat.on_candle({"time": int(r.time), "open": r.open, "high": r.high,
                               "low": r.low, "close": r.close, "volume": r.volume,
                               "isClosed": True}, state)
        if sig:
            ev.append((i, sig.side, sig.kind))
    return ev


def _events(s):
    ev = []
    for col, side, kind in (("cond_long", "long", "entry"), ("cond_short", "short", "entry"),
                            ("bar_exit_long", "long", "exit"), ("bar_exit_short", "short", "exit")):
        ev += [(int(i), side, kind) for i in np.nonzero(s[col].to_numpy())[0]]
    return sorted(ev)


@pytest.mark.parametrize("tf", list(FILES))
@pytest.mark.parametrize("name", list(CONFIGS))
def test_backtest_and_live_decide_on_the_same_bars(tf, name):
    df = _load(tf)
    bt = _events(_run(df, **CONFIGS[name]))
    assert len(bt) >= 8                     # >= 4 round trips even in the sparse configs
    assert bt == _replay(df, CONFIGS[name])


@pytest.mark.parametrize("tf", list(FILES))
@pytest.mark.parametrize("name", ["default", "cross", "mid stop, PT 50%"])
def test_no_look_ahead_cutting_the_future_changes_nothing(tf, name):
    df = _load(tf)
    full = _run(df, **CONFIGS[name])[ENGINE_COLS]
    for k in (1_001, 2_777, 4_500, len(df) - 333):
        cut = _run(df.iloc[:k], **CONFIGS[name])[ENGINE_COLS]
        pd.testing.assert_frame_equal(cut, full.iloc[:k])


@pytest.mark.parametrize("tf", list(FILES))
def test_one_entry_per_day_inside_the_window(tf):
    df = _load(tf)
    s = _run(df)
    entries = np.nonzero((s["cond_long"] | s["cond_short"]).to_numpy())[0]
    ny = pd.to_datetime(df["time"].iloc[entries], unit="s", utc=True).dt.tz_convert(NY)
    assert len(entries) > 10
    assert ny.dt.date.is_unique
    minutes = ny.dt.hour * 60 + ny.dt.minute
    assert ((minutes >= 9 * 60 + 45) & (minutes < 16 * 60)).all()
    assert (ny.dt.dayofweek < 5).all()
