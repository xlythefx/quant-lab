"""
Regime Studio guarantees (services/regime_studio.py + strategies/trend_regimes.py):
  - every detector is causal: a candle's color never changes when later candles arrive;
  - the answer key gets the obvious shapes right (rise = Up, fall = Down, chop = Sideways);
  - turning points work when the data starts with a fall (first pivot = the high);
  - the date split is honest: changing check-period prices can't change any Tune
    score, and the holdout is never colored or scored.
All synthetic data — runs offline, no parquet needed.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from services import regime_studio as rs
from services.strategies import trend_regimes as tr

T0 = 1_600_000_000   # Sep 13, 2020
STEP = 3600          # 1h candles


def _frame(close: np.ndarray, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    n = len(close)
    wiggle = np.abs(rng.normal(0, 0.002, n)) * close
    open_ = np.concatenate(([close[0]], close[:-1]))
    return pd.DataFrame({
        "time": T0 + STEP * np.arange(n),
        "open": open_,
        "high": np.maximum(open_, close) + wiggle,
        "low": np.minimum(open_, close) - wiggle,
        "close": close,
        "volume": rng.uniform(1, 10, n),
    })


def _random_walk(n=4000, seed=1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    drift = np.repeat(rng.normal(0, 0.002, n // 200 + 1), 200)[:n]     # trending stretches
    return _frame(100 * np.exp(np.cumsum(drift + rng.normal(0, 0.01, n))), seed)


@pytest.mark.parametrize("method", list(tr.METHODS))
def test_detectors_are_causal(method):
    df = _random_walk()
    full, _, _ = tr.detect(df, method)
    for k in (300, 1234, 2500, 3999):
        cut, _, _ = tr.detect(df.iloc[:k].reset_index(drop=True), method)
        assert np.array_equal(cut, full[:k]), f"{method}: colors before candle {k} changed"


@pytest.mark.parametrize("method", list(tr.METHODS))
def test_detectors_see_a_clear_trend(method):
    # 1,000 candles of flat noise, then a strong steady rise, then a strong fall.
    rng = np.random.default_rng(3)
    steps = np.concatenate([rng.normal(0, 0.005, 1000), rng.normal(0.004, 0.005, 600),
                            rng.normal(-0.004, 0.005, 600)])
    lab, warm, _ = tr.detect(_frame(100 * np.exp(np.cumsum(steps))), method)
    assert np.mean(lab[1200:1600] == tr.UP) > 0.6
    assert np.mean(lab[1800:2200] == tr.DOWN) > 0.6


def test_answer_key_known_shapes():
    # Built as log-price levels: a range (bouncing in a ~2% band), a clean rise, a clean
    # fall, then a range again. (Not a random walk: random walks drift ~12% over 600
    # candles here and really do contain trend-sized moves — see Part 2's coin-flip test.)
    rng = np.random.default_rng(4)
    i = np.arange(1600)
    rng_band = 0.01 * np.sin(2 * np.pi * i / 40)
    level = np.where(i < 400, 0.0,
             np.where(i < 700, 0.004 * (i - 400),
              np.where(i < 1000, 1.2 - 0.004 * (i - 700), 0.0)))
    c = 100 * np.exp(level + np.where((i < 400) | (i >= 1000), rng_band, 0) + rng.normal(0, 0.002, i.size))
    ans = rs.answer_key(c, swing=5, trend=10)
    assert np.mean(ans[450:650] == tr.UP) > 0.9
    assert np.mean(ans[750:950] == tr.DOWN) > 0.9
    known = ans[1100:1500][ans[1100:1500] != rs.UNKNOWN]
    assert known.size and np.mean(known == tr.SIDE) > 0.6
    assert np.all(ans[:tr.VOL_WINDOW] == rs.UNKNOWN)


def test_turning_points_falling_start():
    # Data opens with a big fall then a big rise: the first turning point is the opening high.
    logc = np.log(np.concatenate([np.linspace(100, 60, 50), np.linspace(60, 90, 50)]))
    piv = rs.turning_points(logc, np.full(logc.size, 0.1))
    assert piv[0] == 0 and abs(piv[1] - 49) <= 1


@pytest.fixture
def fake_data(monkeypatch):
    holder = {}
    monkeypatch.setattr(rs.market_data, "load_parquet", lambda s, tf: holder["df"].copy())
    return holder


def test_split_is_honest(fake_data):
    df = _random_walk(n=6000, seed=7)
    check_start = int(df.time[3000])
    holdout_start = int(df.time[4500])
    params = {"method": "breakout", "check_start": check_start, "holdout_start": holdout_start}

    fake_data["df"] = df
    a = rs.studio("FAKE", "1h", None, None, params)

    # Rewrite every price from the check period on: Tune must not notice.
    df2 = df.copy()
    rng = np.random.default_rng(99)
    for col in ("open", "high", "low", "close"):
        df2.loc[3000:, col] = df2.loc[3000:, col] * np.exp(np.cumsum(rng.normal(0, 0.02, 3000)))
    fake_data["df"] = df2
    b = rs.studio("FAKE", "1h", None, None, params)
    assert a["scores"]["tune"] == b["scores"]["tune"]
    assert a["scores"]["check"] != b["scores"]["check"]

    # Holdout: no colors drawn there, and neither score reaches into it.
    hf = a["meta"]["holdout_from"]
    assert hf == 4500
    for segs in (a["detector"], a["answer"]):
        assert all(e <= hf for _, e, _ in segs)
    assert a["scores"]["check"]["end_time"] < holdout_start
    assert a["meta"]["check_from"] == 3000


def test_view_cap_and_candles(fake_data):
    fake_data["df"] = _random_walk(n=3000, seed=2)
    r = rs.studio("FAKE", "1h", None, None, {"method": "ma_slope", "check_start": T0 + STEP * 2000,
                                             "holdout_start": T0 + STEP * 2600})
    assert len(r["candles"]["time"]) == r["meta"]["view"]["bars"] == 3000
    r2 = rs.studio("FAKE", "1h", None, None, {"method": "ma_slope", "include_candles": False,
                                              "check_start": T0 + STEP * 2000, "holdout_start": T0 + STEP * 2600})
    assert "candles" not in r2


def test_bad_inputs(fake_data):
    fake_data["df"] = _random_walk(n=1000)
    with pytest.raises(ValueError):
        rs.studio("FAKE", "1h", None, None, {"method": "nope"})
    with pytest.raises(ValueError):
        rs.studio("FAKE", "1h", None, None, {"check_start": T0 + 9000, "holdout_start": T0 + 100})
    # out-of-range slider values are clamped, not rejected
    assert tr.method_params("ma_slope", {"ma_length": 99999})["ma_length"] == 400
