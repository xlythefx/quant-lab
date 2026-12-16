"""
ORB Matnifog V3 = V2 (shorts only, 1R target) + break-even close exit.

  - defaults: rr 1, break-even close armed after 4 candles, shorts only, everything
    else = V2's defaults;
  - hand-built days: the 1R target (and 2R when asked); the break-even exit after 0.5R;
    no exit before 0.5R; trigger 0 exits on any close above entry; stop still wins first;
  - on cached BTCUSDT 5m: break-even off, or trigger at the target, = exactly V2, and
    backtest = live replay.
"""
from __future__ import annotations

import os
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from services.strategies.orb_matnifog_v2 import OrbMatnifogV2
from services.strategies.orb_matnifog_v3 import OrbMatnifogV3

NY = ZoneInfo("America/New_York")
ENGINE_COLS = ["cond_long", "cond_short", "bar_exit_long", "bar_exit_short",
               "exit_fill_long", "exit_fill_short"]
D = {"be_arm_by": "distance"}          # the distance tests (default is 4 candles)
RANGE = {f"09:{m:02d}": (100, 101, 99, 100) for m in range(30, 60, 5)}
# Down-break at 10:00, entry at the 10:05 open 98.5 -> stop 101, risk 2.5,
# 0.5R 97.25, 1R 96, 2R 93.5.
BREAK = {"10:00": (99.5, 99.6, 98.4, 98.5), "10:05": (98.5, 98.6, 98.2, 98.4)}


def _day(date_str: str, bars: dict) -> pd.DataFrame:
    rows, t = [], pd.Timestamp(f"{date_str} 09:00", tz=NY)
    end = pd.Timestamp(f"{date_str} 16:30", tz=NY)
    while t <= end:
        o, h, l, c = bars.get(t.strftime("%H:%M"), (98, 98, 98, 98))
        if t.strftime("%H:%M") < "09:30":
            o = h = l = c = 100
        rows.append({"time": int(t.timestamp()), "open": float(o), "high": float(h),
                     "low": float(l), "close": float(c), "volume": 1.0})
        t += pd.Timedelta(minutes=5)
    return pd.DataFrame(rows)


def _at(df, hhmm):
    ny = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert(NY).dt.strftime("%H:%M")
    return int(np.nonzero((ny == hhmm).to_numpy())[0][0])


def _true(s, col):
    return list(np.nonzero(s[col].to_numpy())[0])


def test_defaults():
    p3, p2 = OrbMatnifogV3().p, OrbMatnifogV2().p
    assert p3["rr"] == 1.0 and p3["breakeven_exit"] is True and p3["be_trigger_r"] == 0.5
    assert p3["be_arm_by"] == "bars" and p3["be_after_bars"] == 4
    assert p3["sides"] == {"long": False, "short": True}
    new = {"breakeven_exit", "be_trigger_r", "be_arm_by", "be_after_bars", "be_style",
           "be_lock_r"}
    assert p3["be_style"] == "close"
    assert "time_stop_bars" not in p3                       # removed Dec 13, 2026
    assert {k: v for k, v in p3.items() if k not in new} == \
           {k: v for k, v in p2.items() if k not in new}
    assert OrbMatnifogV2().p["rr"] == 1.0                     # V2 untouched
    assert OrbMatnifogV3.META.id == "orb_matnifog_v3"


def test_registry_sees_each_version_once(caplog):
    from services import strategy_registry as reg
    with caplog.at_level("WARNING", logger=reg.log.name):
        reg.reload_registry()
    for sid, name in (("orb_matnifog_v1", "OrbMatnifogV1"), ("orb_matnifog_v2", "OrbMatnifogV2"),
                      ("orb_matnifog_v3", "OrbMatnifogV3")):
        assert reg.get_strategy_class(sid).__name__ == name
    assert not [r for r in caplog.records if "orb_matnifog" in r.getMessage()]


def test_target_is_1r_and_2r_when_asked():
    df = _day("2026-07-15", {**RANGE, **BREAK, "10:30": (97, 97.2, 93.4, 93.8)})
    s = OrbMatnifogV3({"breakeven_exit": False}).vectorized(df)
    assert _true(s, "cond_short") == [_at(df, "10:00")]
    assert _true(s, "bar_exit_short") == [_at(df, "10:30")]
    assert s["exit_fill_short"].iloc[_at(df, "10:30")] == 96.0
    s2 = OrbMatnifogV3({"rr": 2.0, "breakeven_exit": False}).vectorized(df)
    assert s2["exit_fill_short"].iloc[_at(df, "10:30")] == 93.5


def test_breakeven_after_half_r():
    bars = {**RANGE, **BREAK,
            "10:10": (98.4, 98.4, 97.2, 97.5),      # low reaches 0.5R (97.25) -> armed
            "10:15": (97.5, 98.7, 97.4, 98.6)}      # closes above entry 98.5 -> exit
    df = _day("2026-07-15", bars)
    s = OrbMatnifogV3(D).vectorized(df)
    assert _true(s, "bar_exit_short") == [_at(df, "10:15")]
    assert np.isnan(s["exit_fill_short"].iloc[_at(df, "10:15")])   # next bar's open
    off = OrbMatnifogV3({**D, "breakeven_exit": False}).vectorized(df)
    assert _true(off, "bar_exit_short") != [_at(df, "10:15")]


def test_no_breakeven_before_trigger():
    bars = {**RANGE, **BREAK,
            "10:10": (98.4, 98.4, 97.5, 97.8),      # only 0.4R in profit: not armed
            "10:15": (97.8, 98.7, 97.7, 98.6)}      # close above entry: no exit
    df = _day("2026-07-15", bars)
    s = OrbMatnifogV3(D).vectorized(df)
    assert _at(df, "10:15") not in _true(s, "bar_exit_short")
    s0 = OrbMatnifogV3({**D, "be_trigger_r": 0.0}).vectorized(df)   # trigger 0: any close above
    assert _true(s0, "bar_exit_short") == [_at(df, "10:15")]


def test_same_bar_arm_and_close_back():
    bars = {**RANGE, **BREAK, "10:10": (98.4, 98.8, 97.2, 98.6)}  # touches 0.5R, closes above
    df = _day("2026-07-15", bars)
    assert _true(OrbMatnifogV3(D).vectorized(df), "bar_exit_short") == [_at(df, "10:10")]


def test_stop_still_wins():
    bars = {**RANGE, **BREAK,
            "10:10": (98.4, 98.4, 97.2, 97.5),      # armed
            "10:15": (97.5, 101.2, 97.4, 100.5)}    # touches the stop 101 too
    df = _day("2026-07-15", bars)
    s = OrbMatnifogV3(D).vectorized(df)
    assert _true(s, "bar_exit_short") == [_at(df, "10:15")]
    assert s["exit_fill_short"].iloc[_at(df, "10:15")] == 101.0


def test_armed_by_candles():
    bars = {**RANGE, **BREAK,                       # fill 10:05 = candle 1
            "10:10": (98.4, 98.4, 98.2, 98.3),      # candle 2: armed by 2 candles
            "10:15": (98.3, 98.7, 98.2, 98.6)}      # closes above entry -> exit
    df = _day("2026-07-15", bars)
    p = {"be_arm_by": "bars", "be_after_bars": 2}
    assert _true(OrbMatnifogV3(p).vectorized(df), "bar_exit_short") == [_at(df, "10:15")]
    p3 = {"be_arm_by": "bars", "be_after_bars": 4}  # not armed yet at 10:15
    assert _at(df, "10:15") not in _true(OrbMatnifogV3(p3).vectorized(df), "bar_exit_short")


def test_stop_moves_to_entry():
    bars = {**RANGE, **BREAK,
            "10:10": (98.4, 98.4, 97.2, 97.5),      # armed at 0.5R -> stop 98.5 from 10:15
            "10:15": (97.5, 98.6, 97.4, 98.4)}      # high touches 98.5 -> out at 98.5
    df = _day("2026-07-15", bars)
    s = OrbMatnifogV3({**D, "be_style": "stop"}).vectorized(df)
    assert _true(s, "bar_exit_short") == [_at(df, "10:15")]
    assert s["exit_fill_short"].iloc[_at(df, "10:15")] == 98.5
    s2 = OrbMatnifogV3({**D, "be_style": "stop", "be_lock_r": 0.2}).vectorized(df)  # stop 98.0
    assert s2["exit_fill_short"].iloc[_at(df, "10:15")] == 98.0
    s3 = OrbMatnifogV3({**D, "be_style": "stop", "be_lock_r": -0.2}).vectorized(df)  # stop 99.0
    assert _at(df, "10:15") not in _true(s3, "bar_exit_short")


# ---------------------------------------------------------------- real data
PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "binance", "BTCUSDT_5m.parquet")


def _load():
    if not os.path.exists(PATH):
        pytest.skip("BTCUSDT_5m.parquet not cached")
    return pd.read_parquet(PATH).iloc[-30_000:].reset_index(drop=True)


def _replay(strat, df):
    state, ev = {}, []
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


def test_off_is_v2_and_live_matches():
    df = _load()
    v2 = OrbMatnifogV2().vectorized(df)[ENGINE_COLS]
    for p in ({"breakeven_exit": False}, {**D, "be_trigger_r": 1.0}):   # off, or trigger at target
        pd.testing.assert_frame_equal(OrbMatnifogV3(p).vectorized(df)[ENGINE_COLS], v2)
    d = OrbMatnifogV3().vectorized(df)
    assert d["cond_short"].sum() >= 10
    assert _events(d) != _events(v2)                                 # the default changes exits
    assert _events(d) == _replay(OrbMatnifogV3(), df)
    for p in ({**D, "be_trigger_r": 0.0}, {**D, "rr": 2.0, "be_trigger_r": 1.0},
              {**D, "be_style": "stop", "be_trigger_r": 0.3, "be_lock_r": 0.1},
              {"be_arm_by": "bars", "be_after_bars": 6},
              {"sides": {"long": True, "short": True}}):
        assert _events(OrbMatnifogV3(p).vectorized(df)) == _replay(OrbMatnifogV3(p), df)
