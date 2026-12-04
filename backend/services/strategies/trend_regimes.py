"""
Trend regimes — three simple, causal trend detectors that color every candle
Up (+1), Down (-1) or Sideways (0).

Shared by the Regime Studio (Market Lab) and the regime_trend strategy, so the
colors you tune are exactly the signals a strategy would trade.

Causal: the label at candle i uses only candles <= i (tests/test_regime_studio.py
checks this by cutting the data short and comparing). Nothing here looks ahead.

Strengths are measured in "normal moves" of the coin — its typical candle-to-candle
move over the last VOL_WINDOW candles — so one setting means the same thing on a
calm coin and a wild one.

This file is separate from regime.py on purpose: live VWMA rules import regime.py,
and nothing here changes it. It only borrows regime.py's ADX math (read-only).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from services.strategies.regime import _calc_adx

UP, SIDE, DOWN = 1, 0, -1
VOL_WINDOW = 100          # candles used to measure a coin's "normal move"


# --------------------------------------------------------------------------- #
# Method catalog — one source of truth for the UI sliders (and, later, the AI chat)
# --------------------------------------------------------------------------- #
METHODS: dict[str, dict] = {
    "ma_slope": {
        "label": "Moving-average slope",
        "summary": "Up when the moving average is rising, Down when it is falling, "
                   "Sideways when it is nearly flat.",
        "knobs": [
            {"key": "ma_length", "label": "Average length", "default": 50, "min": 5, "max": 400, "step": 1,
             "help": "How many candles the moving average covers. Bigger = smoother and slower, "
                     "so it turns later but flips less."},
            {"key": "slope_bars", "label": "Slope measured over", "default": 10, "min": 1, "max": 100, "step": 1,
             "help": "How many candles back we look to see whether the average went up or down."},
            {"key": "flat_band", "label": "Flat zone", "default": 0.5, "min": 0.0, "max": 3.0, "step": 0.05,
             "help": "How small the average's change must be to call it flat (Sideways), in normal "
                     "moves of this coin. Bigger = more Sideways, fewer false trends."},
        ],
    },
    "adx_trend": {
        "label": "Trend strength (ADX) + direction",
        "summary": "ADX measures how strong a trend is (not its direction). Strong enough = "
                   "Up or Down by the recent slope of price; otherwise Sideways.",
        "knobs": [
            {"key": "adx_period", "label": "ADX length", "default": 14, "min": 5, "max": 50, "step": 1,
             "help": "Candles used to measure trend strength. Bigger = slower, steadier reading."},
            {"key": "adx_threshold", "label": "Strong enough at", "default": 25, "min": 10, "max": 50, "step": 1,
             "help": "ADX level that counts as a real trend. Higher = only strong trends get colored."},
            {"key": "trend_window", "label": "Direction window", "default": 20, "min": 5, "max": 100, "step": 1,
             "help": "Candles used to decide up vs down (the slope of a straight line through the closes)."},
        ],
    },
    "breakout": {
        "label": "Breakout (new highs / lows)",
        "summary": "Up after price closes above its highest high of the last N candles, Down after "
                   "it closes below the lowest low. A trend ends (Sideways) when price breaks "
                   "the shorter exit range the other way.",
        "knobs": [
            {"key": "entry_lookback", "label": "Breakout range", "default": 20, "min": 5, "max": 300, "step": 1,
             "help": "A close above the highest high (or below the lowest low) of this many candles "
                     "starts a trend. Bigger = only big breakouts count."},
            {"key": "exit_lookback", "label": "Exit range", "default": 10, "min": 2, "max": 150, "step": 1,
             "help": "An uptrend ends when price closes below the lowest low of this many candles "
                     "(mirror for downtrends). Smaller = trends end sooner."},
        ],
    },
}
DEFAULT_METHOD = "ma_slope"


def method_params(method: str, params: dict | None) -> dict:
    """The method's knob values: defaults, overridden by `params`, clamped to range."""
    if method not in METHODS:
        raise ValueError(f"unknown method '{method}' (choose from {', '.join(METHODS)})")
    params = params or {}
    out = {}
    for k in METHODS[method]["knobs"]:
        v = params.get(k["key"], k["default"])
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = float(k["default"])
        v = min(max(v, k["min"]), k["max"])
        out[k["key"]] = int(round(v)) if isinstance(k["default"], int) else v
    return out


# --------------------------------------------------------------------------- #
# Shared pieces
# --------------------------------------------------------------------------- #
def normal_move(close: np.ndarray) -> np.ndarray:
    """Per-candle 'normal move' = std of log returns over the last VOL_WINDOW candles.
    Causal. NaN until enough history."""
    lr = np.diff(np.log(close), prepend=np.nan)
    return pd.Series(lr).rolling(VOL_WINDOW, min_periods=VOL_WINDOW).std().to_numpy()


def _linreg_slope(close: np.ndarray, window: int) -> np.ndarray:
    """Slope of a straight line fitted to the last `window` closes (sign is all we use).
    Causal; same sliding-dot-product trick as regime._regime_features."""
    n = len(close)
    out = np.zeros(n)
    if n < window or window < 2:
        return out
    x = np.arange(window, dtype=float)
    x_dev = x - x.mean()
    out[window - 1:] = np.correlate(close, x_dev, mode="valid") / float(np.dot(x_dev, x_dev))
    out[np.abs(out) < 1e-12 * np.maximum(np.abs(close), 1.0)] = 0.0   # float noise = no direction
    return out


# --------------------------------------------------------------------------- #
# The three detectors
# --------------------------------------------------------------------------- #
def _ma_slope(df: pd.DataFrame, p: dict) -> np.ndarray:
    c = df["close"].to_numpy(dtype=float)
    ema = pd.Series(c).ewm(span=p["ma_length"], adjust=False).mean().to_numpy()
    s = p["slope_bars"]
    change = np.full(len(c), np.nan)
    change[s:] = np.log(ema[s:] / ema[:-s])
    strength = change / (normal_move(c) * np.sqrt(s))     # in normal moves over s candles
    lab = np.zeros(len(c), dtype=np.int8)
    lab[strength > p["flat_band"]] = UP
    lab[strength < -p["flat_band"]] = DOWN
    return lab


def _adx_trend(df: pd.DataFrame, p: dict) -> np.ndarray:
    c = df["close"].to_numpy(dtype=float)
    adx = _calc_adx(df, p["adx_period"]).fillna(0.0).to_numpy()
    slope = _linreg_slope(c, p["trend_window"])
    strong = adx >= p["adx_threshold"]
    lab = np.zeros(len(c), dtype=np.int8)
    lab[strong & (slope > 0)] = UP
    lab[strong & (slope < 0)] = DOWN
    return lab


def _breakout(df: pd.DataFrame, p: dict) -> np.ndarray:
    hi = df["high"].astype(float)
    lo = df["low"].astype(float)
    c = df["close"].to_numpy(dtype=float)
    n_in, n_out = p["entry_lookback"], p["exit_lookback"]
    # Ranges of the PREVIOUS candles (shift 1): today's close is compared with them.
    top = hi.rolling(n_in).max().shift(1).to_numpy()
    bot = lo.rolling(n_in).min().shift(1).to_numpy()
    exit_up = lo.rolling(n_out).min().shift(1).to_numpy()
    exit_dn = hi.rolling(n_out).max().shift(1).to_numpy()
    lab = np.zeros(len(c), dtype=np.int8)
    state = SIDE
    for i in range(len(c)):
        if c[i] > top[i]:
            state = UP
        elif c[i] < bot[i]:
            state = DOWN
        elif state == UP and c[i] < exit_up[i]:
            state = SIDE
        elif state == DOWN and c[i] > exit_dn[i]:
            state = SIDE
        lab[i] = state          # NaN comparisons are False, so warm-up stays SIDE
    return lab


_DETECTORS = {"ma_slope": _ma_slope, "adx_trend": _adx_trend, "breakout": _breakout}


def warmup_bars(method: str, p: dict) -> int:
    """Candles to ignore at the start: indicators still settling. Generous on purpose."""
    if method == "ma_slope":
        need = 3 * p["ma_length"] + p["slope_bars"]
    elif method == "adx_trend":
        need = max(4 * p["adx_period"], p["trend_window"])
    else:
        need = max(p["entry_lookback"], p["exit_lookback"]) + 1
    return int(max(need, VOL_WINDOW + 1))


def detect(df: pd.DataFrame, method: str, params: dict | None = None) -> tuple[np.ndarray, int, dict]:
    """Label every candle Up/Down/Sideways. Returns (labels int8, warmup candles, knob values used)."""
    p = method_params(method, params)
    return _DETECTORS[method](df, p), warmup_bars(method, p), p
