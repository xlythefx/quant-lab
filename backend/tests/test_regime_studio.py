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
    monkeypatch.setattr(rs.market_data, "load_parquet", lambda s, tf, broker=None: holder["df"].copy())
    monkeypatch.setattr(rs.market_data, "list_datasets", lambda: [])
    monkeypatch.setattr(rs.market_data, "broker_for", lambda s, tf: "fake")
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


# --------------------------------------------------------------------------- #
# Part 2 — Trade it, coin-flip, does it predict
# --------------------------------------------------------------------------- #
from services import live_check                                  # noqa: E402
from services.strategies.regime_trend import RegimeTrendStrategy  # noqa: E402


@pytest.mark.parametrize("method", list(tr.METHODS))
def test_trade_it_strategy_is_live_ready(method):
    # on_candle replayed like the alerts daemon (warm-up, forced flat, a restart
    # through JSON) must send the same actions on the same candles as vectorized().
    res = live_check.check(RegimeTrendStrategy, _random_walk(n=2500, seed=11), {"method": method})
    assert res["verdict"] == "LIVE-READY", res


def test_trade_it_go_flat_and_sides():
    df = _random_walk(n=3000, seed=5)
    both = RegimeTrendStrategy({"method": "breakout"}).vectorized(df)
    longs = RegimeTrendStrategy({"method": "breakout", "sides": {"long": True, "short": False}}).vectorized(df)
    labels, warm, _ = tr.detect(df, "breakout")
    # in a long exactly while Up, in a short exactly while Down, flat otherwise
    pos, path = 0, []
    for i in range(len(df)):
        if both.exit_long[i] or both.exit_short[i]:
            pos = 0
        if both.entry_long[i]:
            pos = 1
        elif both.entry_short[i]:
            pos = -1
        path.append(pos)
    path = np.array(path)
    assert np.all(path[:warm] == 0)
    assert np.array_equal(path[warm:] == 1, labels[warm:] == tr.UP)
    assert np.array_equal(path[warm:] == -1, labels[warm:] == tr.DOWN)
    # longs only: same long trades, no shorts
    assert not longs.entry_short.any()
    assert np.array_equal(longs.entry_long.to_numpy(), both.entry_long.to_numpy())
    assert np.array_equal(longs.exit_long.to_numpy(), both.exit_long.to_numpy())


def test_quick_trades_split_by_side():
    df = _random_walk(n=3000, seed=8)
    det, warm, _ = tr.detect(df, "adx_trend")
    q = rs._quick_trade_sums(df.open.to_numpy(float), df.close.to_numpy(float), det, warm, warm, len(df))
    assert q["both"]["n"] == q["long"]["n"] + q["short"]["n"]
    assert q["both"]["sum_pct"] == pytest.approx(q["long"]["sum_pct"] + q["short"]["sum_pct"])


def test_shuffle_keeps_candles_changes_order():
    df = _random_walk(n=2000, seed=9)
    fake = rs._shuffled(df, 500, 1500, seed=1)
    assert len(fake) == 1500
    pd.testing.assert_frame_equal(fake.iloc[:500], df.iloc[:500])          # history stays real
    real_r = np.sort(df.close.to_numpy()[500:1500] / df.close.to_numpy()[499:1499])
    fake_r = np.sort(fake.close.to_numpy()[500:1500] / fake.close.to_numpy()[499:1499])
    assert np.allclose(real_r, fake_r)                                      # same moves...
    assert fake.close.iloc[-1] == pytest.approx(df.close.iloc[1499])        # ...same overall drift
    assert not np.allclose(fake.close.to_numpy()[500:1500], df.close.to_numpy()[500:1500])  # new order
    assert np.all(fake.high >= fake[["open", "close"]].max(axis=1) - 1e-9)
    assert np.all(fake.low <= fake[["open", "close"]].min(axis=1) + 1e-9)


def test_predict_stays_inside_its_period():
    close = np.linspace(100, 200, 1000)
    det = np.zeros(1000, dtype=np.int8)
    out = rs._predict(det, close, 0, 600, fwd=50)
    assert out["all"]["n"] == 550           # the last 50 candles' moves would end past 600
    assert out["side"]["noise"] in (True, False)


def test_trade_stats_units():
    s = rs._trade_stats(np.array([10.0, -5.0, 10.0]), np.array([1.0, 2.0, 3.0]), fee_side_pct=0.0)
    assert s["sum_pct"] == pytest.approx(15.0)
    assert s["all_in_growth_pct"] == pytest.approx((1.1 * 0.95 * 1.1 - 1) * 100)
    assert s["worst_dip_pct"] == pytest.approx(5.0)
    assert s["profit_factor"] == pytest.approx(4.0)
    fees = rs._trade_stats(np.array([1.0]), np.array([1.0]), fee_side_pct=0.1)
    assert fees["after_fees_pct"] == pytest.approx(0.8)


# --------------------------------------------------------------------------- #
# Part 3 — scorecard
# --------------------------------------------------------------------------- #
def test_quick_estimate_equals_the_engine():
    # The scorecard's quick trade sums must be the real engine's trades (no costs).
    from services import portfolio_runner
    from services.portfolio_runner import StrategySpec
    df = _random_walk(n=3000, seed=12)
    for method in tr.METHODS:
        sp = {"method": method, "sides": {"long": True, "short": True}}
        pres = portfolio_runner.run_portfolio(
            [StrategySpec("regime_trend", "FAKE", "1h", sp, 1, "fake")], df_by_spec={0: df},
            risk_overrides={"fee_pct": 0.0, "fee_flat": 0.0, "slippage_bps": 0.0},
            with_chart_data=False, per_strategy_only=True)
        trades = pres["per_strategy"]["regime_trend"]["trades"]
        det, warm, _ = tr.detect(df, method)
        q = rs._quick_trade_sums(df.open.to_numpy(float), df.close.to_numpy(float), det, warm, warm, len(df))
        assert q["both"]["n"] == len(trades), method
        assert q["both"]["sum_pct"] == pytest.approx(sum(t["pnl_pct"] for t in trades), abs=1e-6), method


def test_scorecard_cell(fake_data):
    df = _random_walk(n=6000, seed=13)
    fake_data["df"] = df
    r = rs.scorecard_cell("FAKE", "1h", None, None, {
        "method": "breakout", "runs": 5,
        "check_start": int(df.time[4000]), "holdout_start": int(df.time[5500])})
    for period in ("tune", "check"):
        p = r[period]
        assert not p.get("too_few")
        assert p["both"]["n"] == p["long"]["n"] + p["short"]["n"]
        assert 0 <= p["long"]["beats"] <= p["long"]["runs"] == 5
    # nothing reaches the holdout
    assert r["check"]["end_time"] < int(df.time[5500])
    assert r["tune"]["end_time"] < int(df.time[4000])


def test_longest_file_wins(monkeypatch):
    monkeypatch.setattr(rs.market_data, "list_datasets", lambda: [
        {"symbol": "X", "timeframe": "1h", "broker": "binance", "rows": 17520, "last_time": 2},
        {"symbol": "X", "timeframe": "1h", "broker": "binance_from15m", "rows": 80702, "last_time": 1},
        {"symbol": "X", "timeframe": "4h", "broker": "binance", "rows": 99999, "last_time": 1}])
    assert rs.best_broker("X", "1h") == "binance_from15m"
