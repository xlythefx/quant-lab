"""
ORB Matnifog V2 = V1 with longs off by default (shorts only).

  - defaults: sides = short only, everything else = V1's defaults;
  - registry: V2 registers once under its own id and V1 is not registered twice;
  - hand-built days: a down-break trades short exactly like V1; an up-break is a no-trade day;
  - on cached BTCUSDT 5m: V2 (defaults) decides on exactly the same bars as V1 with
    sides = short only, never goes long, and backtest = live replay.
"""
from __future__ import annotations

import os
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from services.strategies.orb_matnifog_v1 import OrbMatnifogV1
from services.strategies.orb_matnifog_v2 import OrbMatnifogV2

NY = ZoneInfo("America/New_York")
ENGINE_COLS = ["cond_long", "cond_short", "bar_exit_long", "bar_exit_short",
               "exit_fill_long", "exit_fill_short"]
SHORT_ONLY = {"sides": {"long": False, "short": True}}
RANGE = {f"09:{m:02d}": (100, 101, 99, 100) for m in range(30, 60, 5)}


def _day(date_str: str, bars: dict) -> pd.DataFrame:
    rows, t = [], pd.Timestamp(f"{date_str} 09:00", tz=NY)
    end = pd.Timestamp(f"{date_str} 16:30", tz=NY)
    while t <= end:
        o, h, l, c = bars.get(t.strftime("%H:%M"), (100, 100, 100, 100))
        rows.append({"time": int(t.timestamp()), "open": float(o), "high": float(h),
                     "low": float(l), "close": float(c), "volume": 1.0})
        t += pd.Timedelta(minutes=5)
    return pd.DataFrame(rows)


def _at(df, hhmm):
    ny = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert(NY).dt.strftime("%H:%M")
    return int(np.nonzero((ny == hhmm).to_numpy())[0][0])


def _true(s, col):
    return list(np.nonzero(s[col].to_numpy())[0])


def test_defaults_are_v1_with_longs_off():
    v1, v2 = OrbMatnifogV1().p, OrbMatnifogV2().p
    assert v2["sides"] == {"long": False, "short": True}
    assert {k: v for k, v in v2.items() if k != "sides"} == \
           {k: v for k, v in v1.items() if k != "sides"}
    assert OrbMatnifogV1().p["sides"] == {"long": True, "short": True}   # V1 untouched
    assert OrbMatnifogV2.META.id == "orb_matnifog_v2"
    assert OrbMatnifogV2.META.schema is OrbMatnifogV2.PARAM_SCHEMA


def test_registry_sees_each_version_once(caplog):
    from services import strategy_registry as reg
    with caplog.at_level("WARNING", logger=reg.log.name):
        reg.reload_registry()            # re-imports the modules: compare by name, not identity
    assert reg.get_strategy_class("orb_matnifog_v2").__name__ == "OrbMatnifogV2"
    assert reg.get_strategy_class("orb_matnifog_v1").__name__ == "OrbMatnifogV1"
    assert not [r for r in caplog.records if "orb_matnifog" in r.getMessage()]


def test_down_break_trades_short_like_v1():
    bars = {**RANGE,
            "10:00": (99.5, 99.6, 98.4, 98.5),        # first close below 99
            "10:05": (98.5, 98.6, 98.2, 98.4),        # entry 98.5 -> risk 2.5, 1R = 96
            "10:30": (98, 98.2, 95.8, 96.2)}
    df = _day("2026-07-15", bars)
    s2 = OrbMatnifogV2().vectorized(df)
    s1 = OrbMatnifogV1().vectorized(df)
    assert _true(s2, "cond_short") == [_at(df, "10:00")]
    assert s2["stop_price"].iloc[_at(df, "10:05")] == 101.0
    assert s2["exit_fill_short"].iloc[_at(df, "10:30")] == 96.0
    pd.testing.assert_frame_equal(s2[ENGINE_COLS], s1[ENGINE_COLS])


def test_up_break_is_a_no_trade_day():
    bars = {**RANGE,
            "10:00": (100.5, 101.6, 100.4, 101.5),    # first close ABOVE the box
            "10:05": (101.5, 101.8, 101.4, 101.6),
            "11:00": (99.5, 99.6, 98.4, 98.5)}        # a later close below: day already locked
    df = _day("2026-07-15", bars)
    s = OrbMatnifogV2().vectorized(df)
    assert not s["cond_long"].any()
    assert not s["cond_short"].any()
    assert _true(OrbMatnifogV1().vectorized(df), "cond_long") == [_at(df, "10:00")]


# ---------------------------------------------------------------- real data
PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "binance", "BTCUSDT_5m.parquet")


def _load():
    if not os.path.exists(PATH):
        pytest.skip("BTCUSDT_5m.parquet not cached")
    return pd.read_parquet(PATH).iloc[-12_000:].reset_index(drop=True)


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


def test_same_bars_as_v1_short_only_and_live_matches():
    df = _load()
    s2 = OrbMatnifogV2().vectorized(df)
    s1 = OrbMatnifogV1(SHORT_ONLY).vectorized(df)
    pd.testing.assert_frame_equal(s2[ENGINE_COLS], s1[ENGINE_COLS])
    assert not s2["cond_long"].any()
    assert s2["cond_short"].sum() >= 4
    assert _events(s2) == _replay(OrbMatnifogV2(), df)
