"""
Regime Studio — color candles Up / Down / Sideways with a causal detector, and
score how good those colors really are.

Three pieces:
  1. The DETECTOR (services/strategies/trend_regimes.py): causal, what you'd know live.
  2. The ANSWER KEY: hindsight "true trend", drawn the way a trader draws swings by
     hand (a zigzag). It may look ahead because it only grades — it never trades.
       - a turning point = price reversed by at least `swing` typical candle moves;
       - a leg (turning point to turning point) that travels at least `trend`
         typical candle moves is Up or Down; a shorter leg is Sideways;
       - before the first / after the last confirmed turning point = unknown.
     "Typical candle move" = the coin's recent candle-to-candle move, so one setting
     is fair on calm and wild coins alike.
     (A look-ahead "triple-barrier" key was tried first, Dec 04, 2026: it measures
     prediction, not description, and flickered — trends averaged ~14 candles on
     BTC 1h. Prediction is Part 2's "does it predict?" test.)
  3. The DATE SPLIT: Tune (adjust freely) | Check (look once) | Holdout (locked).
     Scores are computed separately for Tune and Check; the holdout is never scored
     and its colors are hidden. The answer key is computed INSIDE each period, so a
     tune-period answer never uses check-period prices.

Colors are computed on the coin's FULL history, then cut to the dates on screen,
so a candle's color never depends on where the view starts.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from services import market_data
from services.quant_metrics import _safe
from services.strategies import trend_regimes as tr

UP, SIDE, DOWN = tr.UP, tr.SIDE, tr.DOWN
UNKNOWN = 9                 # answer key not known (ran out of future candles / warming up)
_HIDDEN = 8                 # display-only: holdout (locked) or detector warm-up
NAMES = {UP: "up", SIDE: "side", DOWN: "down"}

DEFAULT_CHECK_START = 1730851200     # Nov 06, 2024 00:00 UTC
DEFAULT_HOLDOUT_START = 1762387200   # Nov 06, 2025 00:00 UTC (= the sealed ANN BTC holdout)
MAX_VIEW_BARS = 40000                # candles sent to the chart at once
MIN_SCORE_BARS = 50

ANSWER_KNOBS = [
    {"key": "swing", "label": "Swing size", "default": 5.0, "min": 1.0, "max": 40.0, "step": 0.5,
     "help": "A turning point needs price to reverse at least this many typical candle moves. "
             "Smaller = more, shorter swings. Bigger = only major turns count."},
    {"key": "trend", "label": "Trend size", "default": 10.0, "min": 1.0, "max": 80.0, "step": 0.5,
     "help": "A swing that travels at least this many typical candle moves is a trend (Up or Down). "
             "Shorter swings are Sideways. Set it below the swing size and nothing is Sideways."},
]


def catalog() -> dict:
    """Everything the UI needs to draw the sliders."""
    return {
        "methods": tr.METHODS,
        "default_method": tr.DEFAULT_METHOD,
        "answer_knobs": ANSWER_KNOBS,
        "defaults": {"check_start": DEFAULT_CHECK_START, "holdout_start": DEFAULT_HOLDOUT_START},
        "max_view_bars": MAX_VIEW_BARS,
    }


def _answer_params(params: dict | None) -> dict:
    params = params or {}
    out = {}
    for k in ANSWER_KNOBS:
        try:
            v = float(params.get(k["key"], k["default"]))
        except (TypeError, ValueError):
            v = float(k["default"])
        v = min(max(v, k["min"]), k["max"])
        out[k["key"]] = int(round(v)) if isinstance(k["default"], int) else v
    return out


# --------------------------------------------------------------------------- #
# Answer key (hindsight — grading only, never traded)
# --------------------------------------------------------------------------- #
def turning_points(logc: np.ndarray, thr: np.ndarray) -> list[int]:
    """Zigzag turning points on log closes: a high (low) is confirmed once price
    falls (rises) at least thr[that candle] below (above) it. Alternates low/high."""
    n = len(logc)
    ok = np.flatnonzero(np.isfinite(thr))
    if ok.size == 0:
        return []
    i0 = int(ok[0])
    piv: list[int] = []
    direction = 0                      # 0 = undecided, 1 = rising, -1 = falling
    hi_i = lo_i = i0                   # highest high / lowest low of the current leg
    for i in range(i0 + 1, n):
        x = logc[i]
        if direction == 0:             # first turning point: whichever side confirms first
            if x > logc[hi_i]:
                hi_i = i
            if x < logc[lo_i]:
                lo_i = i
            up_ok = x - logc[lo_i] >= thr[lo_i]
            dn_ok = logc[hi_i] - x >= thr[hi_i]
            if up_ok and (not dn_ok or lo_i > hi_i):
                piv.append(lo_i)
                direction = 1
                hi_i = lo_i + int(np.argmax(logc[lo_i:i + 1]))
            elif dn_ok:
                piv.append(hi_i)
                direction = -1
                lo_i = hi_i + int(np.argmin(logc[hi_i:i + 1]))
        elif direction == 1:
            if x > logc[hi_i]:
                hi_i = i
            elif logc[hi_i] - x >= thr[hi_i]:
                piv.append(hi_i)
                direction, lo_i = -1, i
        else:
            if x < logc[lo_i]:
                lo_i = i
            elif x - logc[lo_i] >= thr[lo_i]:
                piv.append(lo_i)
                direction, hi_i = 1, i
    return piv


def answer_key(close: np.ndarray, swing: float, trend: float, sigma: np.ndarray | None = None) -> np.ndarray:
    """Per-candle hindsight trend: UP / DOWN / SIDE, or UNKNOWN (no confirmed leg yet).
    `sigma` = typical candle move per candle (log units); computed from `close` if omitted.
    Pass the sigma of the FULL history when `close` is a slice, so warm-up isn't repeated."""
    c = np.asarray(close, dtype=float)
    n = len(c)
    lab = np.full(n, UNKNOWN, dtype=np.int8)
    if n < 3:
        return lab
    sig = tr.normal_move(c) if sigma is None else np.asarray(sigma, dtype=float)
    logc = np.log(c)
    piv = turning_points(logc, swing * sig)
    for a, b in zip(piv[:-1], piv[1:]):
        size = (logc[b] - logc[a]) / sig[a]          # leg length in typical candle moves
        lab[a:b] = UP if size >= trend else DOWN if size <= -trend else SIDE
    return lab


# --------------------------------------------------------------------------- #
# Scores
# --------------------------------------------------------------------------- #
def _runs(a: np.ndarray):
    """(start, end_exclusive, value) for each run of equal values."""
    if a.size == 0:
        return []
    cuts = np.flatnonzero(np.diff(a) != 0) + 1
    starts = np.concatenate(([0], cuts))
    ends = np.concatenate((cuts, [a.size]))
    return [(int(s), int(e), int(a[s])) for s, e in zip(starts, ends)]


def _scores(det: np.ndarray, ans: np.ndarray, lo: int, hi: int, bar_sec: float, times: np.ndarray) -> dict:
    """How well the detector matches the answer key on candles [lo, hi)."""
    out = {"bars": int(max(0, hi - lo)),
           "start_time": int(times[lo]) if hi > lo else None,
           "end_time": int(times[hi - 1]) if hi > lo else None}
    if hi - lo < MIN_SCORE_BARS:
        out["too_few"] = True
        return out
    d = det[lo:hi]
    a = ans[lo:hi]
    known = a != UNKNOWN
    dk, ak = d[known], a[known]
    if dk.size < MIN_SCORE_BARS:
        out["too_few"] = True
        return out

    pct = lambda x: _safe(100.0 * float(x))
    ans_share = {NAMES[v]: pct(np.mean(ak == v)) for v in (UP, SIDE, DOWN)}
    det_share = {NAMES[v]: pct(np.mean(dk == v)) for v in (UP, SIDE, DOWN)}
    agreement = pct(np.mean(dk == ak))
    lazy_name = max(ans_share, key=ans_share.get)
    lazy = ans_share[lazy_name]

    when_said = {}
    for v in (UP, SIDE, DOWN):
        m = dk == v
        when_said[NAMES[v]] = {
            "n": int(m.sum()),
            "right_pct": pct(np.mean(ak[m] == v)) if m.any() else None,
            "base_pct": ans_share[NAMES[v]],
        }

    flips = int(np.count_nonzero(d[1:] != d[:-1]))
    days = d.size * bar_sec / 86400.0

    # Lag: for each answer-key trend, how many candles until the detector shows that color
    # (inside the trend). Never showing it while the trend lasts = missed.
    trend = {}
    all_lags, all_n, all_caught = [], 0, 0
    for v in (UP, DOWN):
        lags, n_runs = [], 0
        for s, e, val in _runs(a):
            if val != v:
                continue
            n_runs += 1
            hits = np.flatnonzero(d[s:e] == v)
            if hits.size:
                lags.append(int(hits[0]))
        trend[NAMES[v]] = {
            "n": n_runs,
            "caught_pct": pct(len(lags) / n_runs) if n_runs else None,
            "median_lag_bars": _safe(float(np.median(lags))) if lags else None,
        }
        all_lags += lags
        all_n += n_runs
        all_caught += len(lags)
    med = float(np.median(all_lags)) if all_lags else None
    trend["all"] = {
        "n": all_n,
        "caught_pct": pct(all_caught / all_n) if all_n else None,
        "median_lag_bars": _safe(med) if med is not None else None,
        "median_lag_hours": _safe(med * bar_sec / 3600.0) if med is not None else None,
    }

    out.update({
        "scored_bars": int(dk.size),
        "agreement_pct": agreement,
        "lazy_pct": lazy,
        "lazy_label": lazy_name,
        "gain_pts": _safe(agreement - lazy),
        "answer_share": ans_share,
        "detector_share": det_share,
        "when_said": when_said,
        "flips_per_day": _safe(flips / days) if days > 0 else None,
        "trends": trend,
    })
    return out


# --------------------------------------------------------------------------- #
# Main entry
# --------------------------------------------------------------------------- #
def _segments(codes: np.ndarray) -> list:
    """[[start, end_exclusive, "up"|"side"|"down"], ...] — hidden/unknown runs left out."""
    return [[s, e, NAMES[v]] for s, e, v in _runs(codes) if v in NAMES]


def studio(symbol, timeframe, start, end, params=None) -> dict:
    params = params or {}
    method = params.get("method") or tr.DEFAULT_METHOD
    ap = _answer_params(params.get("answer"))
    check_start = int(params.get("check_start") or DEFAULT_CHECK_START)
    holdout_start = int(params.get("holdout_start") or DEFAULT_HOLDOUT_START)
    if check_start >= holdout_start:
        raise ValueError("The check period must start before the holdout.")

    df = market_data.load_parquet(symbol, timeframe).reset_index(drop=True)
    n = len(df)
    if n < tr.VOL_WINDOW * 2:
        raise ValueError(f"Only {n} candles of {symbol} {timeframe}; need at least {tr.VOL_WINDOW * 2}.")
    times = df["time"].to_numpy(dtype=np.int64)
    bar_sec = float(np.median(np.diff(times)))

    det, warm, knobs = tr.detect(df, method, params.get("knobs"))

    # Date split (indices). The answer key is built separately inside Tune and Check,
    # so neither period's answer uses the other's prices. The holdout gets none.
    close = df["close"].to_numpy(dtype=float)
    sig = tr.normal_move(close)
    b1 = int(np.searchsorted(times, check_start))
    b2 = int(np.searchsorted(times, holdout_start))
    ans = np.full(n, UNKNOWN, dtype=np.int8)
    for a, b in ((0, b1), (b1, b2)):
        if b - a >= 3:
            ans[a:b] = answer_key(close[a:b], ap["swing"], ap["trend"], sig[a:b])
    scores = {
        "tune": _scores(det, ans, warm, max(warm, b1), bar_sec, times),
        "check": _scores(det, ans, max(warm, b1), max(warm, b1, b2), bar_sec, times),
    }

    # View window (what's drawn), capped.
    lo = int(np.searchsorted(times, int(start))) if start is not None else 0
    hi = int(np.searchsorted(times, int(end), side="right")) if end is not None else n
    capped = hi - lo > MAX_VIEW_BARS
    if capped:
        lo = hi - MAX_VIEW_BARS
    if hi <= lo:
        raise ValueError("No candles in the selected date range.")

    det_v = det[lo:hi].copy()
    ans_v = ans[lo:hi].copy()
    idx = np.arange(lo, hi)
    det_v[idx < warm] = _HIDDEN
    ans_v[idx < warm] = _HIDDEN
    det_v[idx >= b2] = _HIDDEN       # holdout: colors stay hidden
    ans_v[idx >= b2] = _HIDDEN

    result = {
        "meta": {
            "symbol": symbol, "timeframe": timeframe, "bars": n,
            "first_time": int(times[0]), "last_time": int(times[-1]),
            "bar_seconds": bar_sec,
            "method": method, "knobs": knobs, "answer": ap,
            "warmup_bars": warm,
            "check_start": check_start, "holdout_start": holdout_start,
            "view": {"start_time": int(times[lo]), "end_time": int(times[hi - 1]),
                     "bars": int(hi - lo), "capped": bool(capped)},
            # indices inside the view where the check period / locked holdout begin
            # (0 = it started before the view, None = it starts after the view)
            "check_from": int(b1 - lo) if lo <= b1 < hi else (0 if b1 < lo else None),
            "holdout_from": int(b2 - lo) if lo <= b2 < hi else (0 if b2 < lo else None),
        },
        "detector": _segments(det_v),
        "answer": _segments(ans_v),
        "scores": scores,
    }
    if params.get("include_candles", True):
        # Columns, not one object per candle: ~40% smaller on the wire.
        sl = df.iloc[lo:hi]
        result["candles"] = {
            "time": sl["time"].astype(np.int64).tolist(),
            **{k: sl[k].astype(float).tolist() for k in ("open", "high", "low", "close")},
        }
    return result
