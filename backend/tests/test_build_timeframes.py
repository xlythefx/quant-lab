"""scripts/build_timeframes.py: candles merge like the exchange's, the unfinished newest one is
dropped, an hour with a missing 15m candle is still built, and built files carry their mark."""
from __future__ import annotations

import importlib.util
import os

import pandas as pd

_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "build_timeframes.py")
_spec = importlib.util.spec_from_file_location("build_timeframes", _PATH)
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)

H = 3600


def _bars(times):
    n = len(times)
    return pd.DataFrame({"time": times, "open": [float(i) for i in range(n)],
                         "high": [i + 10.0 for i in range(n)], "low": [i - 10.0 for i in range(n)],
                         "close": [i + 0.5 for i in range(n)], "volume": [1.0] * n})


def test_merges_like_the_exchange():
    df = _bars([0, 900, 1800, 2700, H, H + 900, H + 1800, H + 2700])
    out = bt.build(df, 900, H)
    assert out["time"].tolist() == [0, H]
    first = out.iloc[0]
    assert (first.open, first.high, first.low, first.close, first.volume) == (0.0, 13.0, -10.0, 3.5, 4.0)


def test_unfinished_newest_candle_dropped():
    out = bt.build(_bars([0, 900, 1800, 2700, H, H + 900]), 900, H)
    assert out["time"].tolist() == [0]


def test_gap_hour_still_built():
    # 900 missing (exchange down): the hour is built from the three candles that traded
    out = bt.build(_bars([0, 1800, 2700, H, H + 900, H + 1800, H + 2700]), 900, H)
    assert out["time"].tolist() == [0, H] and out.iloc[0].volume == 3.0


def test_4h_starts_on_utc_boundaries():
    day = 1_700_000_000 // 86_400 * 86_400            # a UTC midnight
    times = [day + i * 900 for i in range(96)]       # one full day of 15m
    out = bt.build(_bars(times), 900, 4 * H)
    assert len(out) == 6 and all((t - day) % (4 * H) == 0 for t in out["time"])


def test_written_file_is_marked(tmp_path):
    out = bt.build(_bars([0, 900, 1800, 2700]), 900, H)
    p = tmp_path / "X_1h.parquet"
    bt.write_marked(out, p, {"base_timeframe": "15m"})
    assert bt.built_info(p) == {"base_timeframe": "15m"}
    pd.testing.assert_frame_equal(pd.read_parquet(p), out)
