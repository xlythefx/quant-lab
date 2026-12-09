"""
ORB Matnifog V1.

Hand-built days (5m bars, New York clock; box 09:30-10:00 = high 101, low 99, middle 100)
check each rule exactly:
  - breakout -> long at the first close above the box; 1R target from the real entry;
  - stop wins when one bar touches both; gaps fill at the open; a fill bar that opens
    through the stop is stopped at that open;
  - edge / middle retest: touch + close back on the breakout side, never the break bar;
  - a close through the other side of the box kills the setup;
  - one trade per day; the first break decides the day; weekends never trade; the box
    follows New York daylight saving; day-end close-out uses the clock.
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

from services.strategies.orb_matnifog_v1 import OrbMatnifogV1

NY = ZoneInfo("America/New_York")
ENGINE_COLS = ["cond_long", "cond_short", "bar_exit_long", "bar_exit_short",
               "exit_fill_long", "exit_fill_short"]

# Box 09:30-10:00 NY (six 5m bars): high 101, low 99, middle 100.
RANGE = {f"09:{m:02d}": (100, 101, 99, 100) for m in range(30, 60, 5)}
BREAK_UP = {"10:00": (100.5, 101.6, 100.4, 101.5)}         # first close above 101
FILL_UP = {"10:05": (101.5, 101.8, 101.4, 101.6)}          # entry 101.5 -> risk 2.5, 1R = 104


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
    return OrbMatnifogV1(params).vectorized(df)


def _true(s, col):
    return list(np.nonzero(s[col].to_numpy())[0])


# ---------------------------------------------------------------- hand-built days
def test_breakout_long_exits_at_1r_target():
    df = _day("2026-07-15", {**RANGE, **BREAK_UP, **FILL_UP, "10:30": (101.6, 104.2, 101.5, 104)})
    s = _run(df)
    assert _true(s, "cond_long") == [_at(df, "10:00")]           # signal at the break close
    assert _true(s, "entry_long") == [_at(df, "10:05")]          # filled at the next open
    assert s["target_price"].iloc[_at(df, "10:05")] == 104.0     # 101.5 + 1 x (101.5 - 99)
    assert s["stop_price"].iloc[_at(df, "10:05")] == 99.0        # the box low
    assert _true(s, "bar_exit_long") == [_at(df, "10:30")]
    assert s["exit_fill_long"].iloc[_at(df, "10:30")] == 104.0
    assert not s["cond_short"].any()
    i = _at(df, "10:00")
    assert np.isnan(s["orb_high_disp"].iloc[i - 1])              # no box while it forms
    assert (s["orb_high_disp"].iloc[i], s["orb_low_disp"].iloc[i],
            s["orb_mid_disp"].iloc[i]) == (101.0, 99.0, 100.0)


def test_rr_setting_moves_the_target():
    df = _day("2026-07-15", {**RANGE, **BREAK_UP, **FILL_UP, "10:30": (101.6, 104.2, 101.5, 104)})
    s = _run(df, rr=2.0)
    assert s["target_price"].iloc[_at(df, "10:05")] == 106.5     # 101.5 + 2 x 2.5
    assert _true(s, "bar_exit_long") == [_at(df, "15:55")]       # 104.2 is not enough now


def test_stop_wins_when_one_bar_touches_both():
    df = _day("2026-07-15", {**RANGE, **BREAK_UP, **FILL_UP, "10:30": (101, 104.5, 98.5, 100)})
    s = _run(df)
    assert _true(s, "bar_exit_long") == [_at(df, "10:30")]
    assert s["exit_fill_long"].iloc[_at(df, "10:30")] == 99.0    # the stop, not the target


def test_gap_through_the_stop_fills_at_the_open():
    df = _day("2026-07-15", {**RANGE, **BREAK_UP, **FILL_UP, "10:30": (98, 98.5, 97.5, 98)})
    s = _run(df)
    assert s["exit_fill_long"].iloc[_at(df, "10:30")] == 98.0    # worse than the 99 stop


def test_fill_bar_opening_through_the_stop_is_stopped_at_its_open():
    df = _day("2026-07-15", {**RANGE, **BREAK_UP, "10:05": (98.5, 99, 98, 98.8)})
    s = _run(df)
    i = _at(df, "10:05")
    assert _true(s, "entry_long") == [i]                         # live bought too
    assert _true(s, "bar_exit_long") == [i]                      # ...and is out at once
    assert s["exit_fill_long"].iloc[i] == 98.5
    assert np.isnan(s["target_price"].iloc[i])                   # no risk -> no target


def test_day_end_close_out_uses_the_clock():
    df = _day("2026-07-15", {**RANGE, **BREAK_UP, **FILL_UP})
    s = _run(df)
    i = _at(df, "15:55")                                         # last bar that starts before 16:00
    assert _true(s, "bar_exit_long") == [i]
    assert np.isnan(s["exit_fill_long"].iloc[i])                 # -> the 16:00 bar's open


def test_half_day_closes_at_the_first_bar_past_the_close_out():
    df = _day("2026-07-15", {**RANGE, **BREAK_UP, **FILL_UP})
    early = df[df["time"] < int(pd.Timestamp("2026-07-15 13:15", tz=NY).timestamp())]
    reopen = int(pd.Timestamp("2026-07-15 18:00", tz=NY).timestamp())
    late = pd.DataFrame([{"time": reopen + k * 300, "open": 100.5, "high": 100.5, "low": 100.5,
                          "close": 100.5, "volume": 1.0} for k in range(3)])
    late.loc[0, ["high", "low"]] = [104.5, 98.5]        # reopen bar touches target AND stop
    df = pd.concat([early, late], ignore_index=True)    # market shut 13:15-18:00
    s = _run(df)
    i = len(early)                                      # the 18:00 reopen bar
    assert _true(s, "bar_exit_long") == [i]
    assert s["exit_fill_long"].iloc[i] == 100.5         # its open: neither the stop nor the target


RETEST_DAY = {**RANGE, **BREAK_UP,                      # break bar also dips to 100.4: ignored
              "10:05": (101.5, 102, 101.3, 101.8),      # no touch
              "10:10": (101.8, 101.9, 100.9, 101.2),    # touches the edge 101, closes above
              "10:15": (101.2, 101.3, 99.8, 100.1),     # touches the middle 100, closes above
              "10:20": (100.1, 100.6, 100.05, 100.5)}


def test_each_entry_mode_fires_on_its_own_bar():
    df = _day("2026-07-15", RETEST_DAY)
    assert _true(_run(df, entry_mode="breakout"), "cond_long") == [_at(df, "10:00")]
    assert _true(_run(df, entry_mode="edge_retest"), "cond_long") == [_at(df, "10:10")]
    assert _true(_run(df, entry_mode="mid_retest"), "cond_long") == [_at(df, "10:15")]


def test_middle_retest_trade_levels():
    df = _day("2026-07-15", RETEST_DAY)
    s = _run(df, entry_mode="mid_retest")
    i = _at(df, "10:20")                                         # fill bar: open 100.1
    assert _true(s, "entry_long") == [i]
    assert s["stop_price"].iloc[i] == 99.0
    assert s["target_price"].iloc[i] == pytest.approx(101.2)     # 100.1 + 1.1: ~ the box top


def test_retest_needs_the_close_back_on_the_breakout_side():
    bars = {**RETEST_DAY,
            "10:10": (101.8, 101.9, 100.9, 100.95),   # touches 101 but closes inside the box
            "10:15": (100.95, 101.0, 99.8, 99.9),     # touches 100 but closes below it
            "10:20": (99.9, 100.6, 99.9, 100.5)}      # touches 100, closes back above it
    df = _day("2026-07-15", bars)
    assert _true(_run(df, entry_mode="mid_retest"), "cond_long") == [_at(df, "10:20")]
    # Edge: 10:20 closes inside the box; the next bar that touches 101 and closes above it
    # never comes (the rest of the day is flat at 100).
    assert not _run(df, entry_mode="edge_retest")["cond_long"].any()


def test_close_through_the_other_side_kills_the_setup():
    bars = {**RANGE, **BREAK_UP,
            "10:05": (101.5, 101.5, 98.5, 98.8),      # closes below the box low: failed
            "10:10": (98.8, 101.2, 98.8, 101.1)}      # retest-shaped bar: must NOT trade
    df = _day("2026-07-15", bars)
    for mode in ("edge_retest", "mid_retest"):
        s = _run(df, entry_mode=mode)
        assert not s["cond_long"].any() and not s["cond_short"].any()


def test_short_mirror():
    bars = {**RANGE,
            "10:00": (99.5, 99.6, 98.4, 98.5),        # first close below 99
            "10:05": (98.5, 98.6, 98.2, 98.4),        # entry 98.5 -> risk 2.5, 1R = 96
            "10:30": (98, 98.2, 95.8, 96.2)}
    df = _day("2026-07-15", bars)
    s = _run(df)
    assert _true(s, "cond_short") == [_at(df, "10:00")]
    assert s["stop_price"].iloc[_at(df, "10:05")] == 101.0
    assert _true(s, "bar_exit_short") == [_at(df, "10:30")]
    assert s["exit_fill_short"].iloc[_at(df, "10:30")] == 96.0
    assert not s["cond_long"].any()


def test_one_trade_per_day():
    df = _day("2026-07-15", {**RANGE, **BREAK_UP, **FILL_UP, "10:30": (101, 101, 98.5, 99),
                             "11:00": (100.5, 101.6, 100.4, 101.5)})
    s = _run(df)
    assert _true(s, "bar_exit_long") == [_at(df, "10:30")]       # stopped out
    assert _true(s, "cond_long") == [_at(df, "10:00")]           # the 11:00 break is ignored


def test_first_break_decides_the_day():
    bars = {**RANGE, **BREAK_UP, "11:00": (99.5, 99.6, 98.4, 98.5)}   # later break below
    df = _day("2026-07-15", bars)
    s = _run(df, sides={"long": False, "short": True})
    assert not s["cond_short"].any() and not s["cond_long"].any()


def test_box_follows_new_york_daylight_saving():
    for date_str, utc_hour in (("2026-07-15", 14), ("2026-01-14", 15)):   # EDT vs EST
        df = _day(date_str, {**RANGE, **BREAK_UP, **FILL_UP})
        s = _run(df)
        first = int(np.nonzero(s["orb_high_disp"].notna().to_numpy())[0][0])
        ts = pd.Timestamp(int(df["time"].iloc[first]), unit="s", tz="UTC")
        assert (ts.hour, ts.minute) == (utc_hour, 0)              # 10:00 New York
        assert s["cond_long"].sum() == 1


def test_weekends_never_trade():
    df = _day("2026-07-18", {**RANGE, **BREAK_UP, **FILL_UP})    # a Saturday
    assert pd.Timestamp("2026-07-18").dayofweek == 5
    s = _run(df)
    assert not s["cond_long"].any() and s["orb_high_disp"].isna().all()


# ---------------------------------------------------------------- real data
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "binance")
FILES = {"5m": ("BTCUSDT_5m.parquet", 12_000), "15m": ("BTCUSDT_15m.parquet", 8_000)}
CONFIGS = {
    "breakout": {},
    "edge retest": {"entry_mode": "edge_retest"},
    "middle retest": {"entry_mode": "mid_retest"},
    "2R": {"rr": 2.0},
    "long only": {"sides": {"long": True, "short": False}},
    "Berlin 09:00, 15 min, flat 12:00": {"timezone": "Europe/Berlin", "open_hour": 9,
                                         "open_minute": 0, "range_minutes": 15,
                                         "flat_hour": 12},
}


def _load(tf):
    name, rows = FILES[tf]
    path = os.path.join(DATA_DIR, name)
    if not os.path.exists(path):
        pytest.skip(f"{name} not cached")
    return pd.read_parquet(path).iloc[-rows:].reset_index(drop=True)


def _replay(df, params):
    strat, state, ev = OrbMatnifogV1(params), {}, []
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
@pytest.mark.parametrize("name", ["breakout", "edge retest", "middle retest"])
def test_no_look_ahead_cutting_the_future_changes_nothing(tf, name):
    df = _load(tf)
    full = _run(df, **CONFIGS[name])[ENGINE_COLS]
    for k in (1_001, 2_777, 4_500, len(df) - 333):
        cut = _run(df.iloc[:k], **CONFIGS[name])[ENGINE_COLS]
        pd.testing.assert_frame_equal(cut, full.iloc[:k])


@pytest.mark.parametrize("tf", list(FILES))
@pytest.mark.parametrize("name", ["breakout", "edge retest", "middle retest"])
def test_one_entry_per_day_inside_the_window(tf, name):
    df = _load(tf)
    s = _run(df, **CONFIGS[name])
    entries = np.nonzero((s["cond_long"] | s["cond_short"]).to_numpy())[0]
    ny = pd.to_datetime(df["time"].iloc[entries], unit="s", utc=True).dt.tz_convert(NY)
    assert len(entries) > 10
    assert ny.dt.date.is_unique
    minutes = ny.dt.hour * 60 + ny.dt.minute
    assert ((minutes >= 10 * 60) & (minutes < 16 * 60)).all()
    assert (ny.dt.dayofweek < 5).all()
