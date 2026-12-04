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

Part 2 (same rules: Tune always, Check only once revealed in the UI, Holdout never):
  4. TRADE IT: the colors run as the regime_trend strategy through the normal
     backtest engine (long while Up, short while Down, flat while Sideways).
     Because Sideways = flat, a both-sides run's long trades ARE the longs-only
     run's trades (and the same for shorts), so one engine run gives all three.
  5. COIN-FLIP TEST: shuffle the order of the candles (keeping each candle's size
     and shape) to destroy any real trend, then re-run detector, answer key and a
     quick trade count on 20 shuffled copies. Real must clearly beat the fakes.
  6. DOES IT PREDICT?: average move over the next N candles after each color,
     vs after any candle, with a noise band.

Part 3:
  7. SCORECARD: the same settings on many coins x timeframes, one cell per request.
     Each cell = the quick trade estimate (equals the engine, see the tests) vs 20
     shuffled copies, for Tune and Check (the UI hides Check until revealed).

Data: always the saved file with the MOST candles for that coin + timeframe. A 1h
built from 15m (since 2017) beats a 2-year 1h download; the short one left the Tune
period with a few months (found Dec 04, 2026).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from services import market_data, risk_config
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
DEFAULT_FWD = 24                     # "does it predict?": candles ahead
FAKE_RUNS = 20                       # coin-flip test: shuffled copies
LIVE_HISTORY = 1000                  # candles a fresh live runner starts with (alerts_daemon)

ANSWER_KNOBS = [
    {"key": "swing", "label": "Swing size", "default": 5.0, "min": 1.0, "max": 40.0, "step": 0.5,
     "help": "A turning point needs price to reverse at least this many typical candle moves. "
             "Smaller = more, shorter swings. Bigger = only major turns count."},
    {"key": "trend", "label": "Trend size", "default": 10.0, "min": 1.0, "max": 80.0, "step": 0.5,
     "help": "A swing that travels at least this many typical candle moves is a trend (Up or Down). "
             "Shorter swings are Sideways. Set it below the swing size and nothing is Sideways."},
]


def best_broker(symbol: str, timeframe: str) -> str | None:
    """The broker folder holding the saved file with the most candles for this coin +
    timeframe (ties: the one that runs later)."""
    rows = [d for d in market_data.list_datasets()
            if d.get("symbol") == symbol and d.get("timeframe") == timeframe]
    if not rows:
        return market_data.broker_for(symbol, timeframe)
    return max(rows, key=lambda d: (d.get("rows") or 0, d.get("last_time") or 0))["broker"]


def _load(symbol: str, timeframe: str) -> tuple[pd.DataFrame, str]:
    broker = best_broker(symbol, timeframe)
    if broker is None:
        raise FileNotFoundError(f"No saved data for {symbol} {timeframe}.")
    return market_data.load_parquet(symbol, timeframe, broker).reset_index(drop=True), broker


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

    df, broker = _load(symbol, timeframe)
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
    fwd = int(min(max(int(params.get("fwd") or DEFAULT_FWD), 1), 500))
    predict = {
        "fwd": fwd,
        "tune": _predict(det, close, warm, max(warm, b1), fwd),
        "check": _predict(det, close, max(warm, b1), max(warm, b1, b2), fwd),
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
            "symbol": symbol, "timeframe": timeframe, "broker": broker, "bars": n,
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
        "predict": predict,
    }
    if params.get("include_candles", True):
        # Columns, not one object per candle: ~40% smaller on the wire.
        sl = df.iloc[lo:hi]
        result["candles"] = {
            "time": sl["time"].astype(np.int64).tolist(),
            **{k: sl[k].astype(float).tolist() for k in ("open", "high", "low", "close")},
        }
    return result


# --------------------------------------------------------------------------- #
# Part 2 — Does it predict?
# --------------------------------------------------------------------------- #
def _predict(det: np.ndarray, close: np.ndarray, lo: int, hi: int, fwd: int) -> dict:
    """Average % move over the next `fwd` candles after each color, vs after any candle,
    on candles [lo, hi). The move must finish inside the period (no peeking past it).
    `se_pct`: standard error of the gap, counting only ~n/fwd independent windows
    (the windows overlap), so "noise" = the gap is within ±2 SE."""
    end = hi - fwd
    if end - lo < MIN_SCORE_BARS:
        return {"too_few": True}
    idx = np.arange(lo, end)
    move = (close[idx + fwd] / close[idx] - 1.0) * 100.0
    d = det[lo:end]
    base = float(move.mean())
    out = {"all": {"n": int(move.size), "avg_pct": _safe(base)}}
    for v in (UP, SIDE, DOWN):
        m = move[d == v]
        if m.size < 10:
            out[NAMES[v]] = {"n": int(m.size), "avg_pct": None, "edge_pct": None, "se_pct": None, "noise": True}
            continue
        se = float(m.std(ddof=1)) / np.sqrt(max(1.0, m.size / fwd))
        edge = float(m.mean()) - base
        out[NAMES[v]] = {"n": int(m.size), "avg_pct": _safe(float(m.mean())), "edge_pct": _safe(edge),
                         "se_pct": _safe(se), "noise": bool(abs(edge) <= 2 * se),
                         "up_share_pct": _safe(100.0 * float(np.mean(m > 0)))}
    out["all"]["up_share_pct"] = _safe(100.0 * float(np.mean(move > 0)))
    return out


# --------------------------------------------------------------------------- #
# Part 2 — Trade it (the real engine)
# --------------------------------------------------------------------------- #
VARIANTS = {"both": ("long", "short"), "long": ("long",), "short": ("short",)}


def strategy_params(params: dict) -> dict:
    """Studio settings -> regime_trend params (both sides on; variants are split after)."""
    method = params.get("method") or tr.DEFAULT_METHOD
    return {"method": method, **tr.method_params(method, params.get("knobs")),
            "sides": {"long": True, "short": True}}


def _trade_stats(pcts: np.ndarray, hours: np.ndarray, fee_side_pct: float) -> dict:
    n = int(pcts.size)
    if n == 0:
        return {"n": 0}
    wins, losses = pcts[pcts > 0], pcts[pcts <= 0]
    cum = np.cumsum(pcts)
    dip = float(np.max(np.maximum.accumulate(np.concatenate(([0.0], cum)))[1:] - cum))
    # All-in growth: every trade with the whole account, after fees, compounded — the
    # same units as holding the coin (sum_pct adds trades up; holding compounds).
    growth = float(np.prod(1.0 + (pcts - 2 * fee_side_pct) / 100.0)) - 1.0
    return {
        "n": n,
        "sum_pct": _safe(float(pcts.sum())),
        "after_fees_pct": _safe(float(pcts.sum()) - n * 2 * fee_side_pct),
        "all_in_growth_pct": _safe(100.0 * growth),
        "avg_pct": _safe(float(pcts.mean())),
        "win_rate": _safe(100.0 * wins.size / n),
        "profit_factor": _safe(float(wins.sum() / -losses.sum())) if losses.sum() < 0 else None,
        "worst_dip_pct": _safe(dip),
        "avg_hold_hours": _safe(float(hours.mean())),
    }


def trade_it(symbol, timeframe, start, end, params=None) -> dict:
    """Run the colors as the regime_trend strategy through the normal engine, up to the
    holdout. Trades are filed under the period they were ENTERED in. Numbers are sums of
    trade % moves (slippage from Risk Settings included; 'after fees' subtracts the Risk
    Settings fee on both sides of every trade) — position size doesn't enter."""
    from services import portfolio_runner
    from services.portfolio_runner import StrategySpec

    params = params or {}
    check_start = int(params.get("check_start") or DEFAULT_CHECK_START)
    holdout_start = int(params.get("holdout_start") or DEFAULT_HOLDOUT_START)
    sp = strategy_params(params)
    df, broker = _load(symbol, timeframe)
    pres = portfolio_runner.run_portfolio(
        [StrategySpec("regime_trend", symbol, timeframe, sp, 1, broker)],
        end_time=holdout_start - 1, with_chart_data=False, per_strategy_only=True)
    trades = pres["per_strategy"].get("regime_trend", {}).get("trades", [])

    rc = risk_config.get()
    fee_side = float(rc.get("fee_pct", 0.0))           # % per side
    et = np.array([t["entry_time"] for t in trades], dtype=np.int64)
    xt = np.array([t["exit_time"] for t in trades], dtype=np.int64)
    side = np.array([t["side"] for t in trades])
    pct = np.array([t["pnl_pct"] for t in trades], dtype=float)
    hours = (xt - et) / 3600.0 if trades else np.zeros(0)

    times = df["time"].to_numpy(dtype=np.int64)
    close = df["close"].to_numpy(dtype=float)
    warm = tr.warmup_bars(sp["method"], sp)
    b1 = int(np.searchsorted(times, check_start))
    b2 = int(np.searchsorted(times, holdout_start))

    def _hold(a, b):
        return _safe((close[b - 1] / close[a] - 1.0) * 100.0) if b - a > 1 else None

    periods = {}
    for name, (lo_t, hi_t, a, b) in {"tune": (0, check_start, warm, b1),
                                     "check": (check_start, holdout_start, max(warm, b1), b2)}.items():
        in_p = (et >= lo_t) & (et < hi_t) if trades else np.zeros(0, bool)
        periods[name] = {
            "hold_pct": _hold(a, b),
            "start_time": int(times[a]) if a < len(times) else None,
            "end_time": int(times[b - 1]) if 0 < b <= len(times) else None,
            **{v: _trade_stats(pct[in_p & np.isin(side, sides)], hours[in_p & np.isin(side, sides)], fee_side)
               for v, sides in VARIANTS.items()},
        }
    return {
        "periods": periods,
        "trades": [[int(a), int(b), 1 if s == "long" else -1] for a, b, s in zip(et, xt, side)],
        "costs": {"fee_pct_side": fee_side, "slippage_bps": float(rc.get("slippage_bps", 0.0))},
        "strategy_params": sp,
    }


# --------------------------------------------------------------------------- #
# Part 2 — Coin-flip test (shuffled candles)
# --------------------------------------------------------------------------- #
def _shuffled(df: pd.DataFrame, a: int, b: int, seed: int) -> pd.DataFrame:
    """Candles [a, b) put in random order, keeping each candle's own move and shape
    (gap from the previous close, close-to-close move, wick sizes). Any trend in that
    stretch is destroyed; how wild the coin is stays the same. Candles before `a`
    stay real (they're the history the detector warms up on)."""
    o = df["open"].to_numpy(float); h = df["high"].to_numpy(float)
    l = df["low"].to_numpy(float); c = df["close"].to_numpy(float)
    first = max(a, 1)
    prev = c[first - 1:b - 1]
    seg = slice(first, b)
    ret, gap = c[seg] / prev, o[seg] / prev
    hi_r, lo_r = h[seg] / c[seg], l[seg] / c[seg]
    order = np.random.default_rng(seed).permutation(b - first)
    new_c = c[first - 1] * np.cumprod(ret[order])
    new_prev = np.concatenate(([c[first - 1]], new_c[:-1]))
    out = df.iloc[:b].copy()
    out.iloc[first:b, out.columns.get_loc("close")] = new_c
    out.iloc[first:b, out.columns.get_loc("open")] = new_prev * gap[order]
    out.iloc[first:b, out.columns.get_loc("high")] = new_c * hi_r[order]
    out.iloc[first:b, out.columns.get_loc("low")] = new_c * lo_r[order]
    return out


def _quick_trade_sums(open_: np.ndarray, close: np.ndarray, det: np.ndarray, warm: int, a: int, b: int) -> dict:
    """Sum of trade % moves per variant, before costs: signal at a candle's close, fill at
    the next open (like the engine), trades entered in [a, b). The series ends at b, so
    a trade still open there closes at the last close — same for real and fake."""
    out = {}
    for v, sides in VARIANTS.items():
        tgt = np.zeros(b, dtype=np.int8)
        if "long" in sides:
            tgt[det[:b] == UP] = 1
        if "short" in sides:
            tgt[det[:b] == DOWN] = -1
        tgt[:warm] = 0
        total, growth, n = 0.0, 1.0, 0
        for s, e, val in _runs(tgt):
            if val == 0 or s < a or s + 1 >= b:
                continue
            entry = open_[s + 1]
            exit_ = open_[e + 1] if e + 1 < b else close[b - 1]
            r = val * (exit_ / entry - 1.0)
            total += r * 100.0
            growth *= 1.0 + r
            n += 1
        out[v] = {"sum_pct": _safe(total), "growth_pct": _safe((growth - 1.0) * 100.0), "n": n}
    return out


def _one_world(df: pd.DataFrame, a: int, b: int, method: str, knobs: dict, ap: dict) -> dict:
    """Detector + answer key + quick trades on candles [a, b) of `df` (history before a)."""
    det, warm, _ = tr.detect(df, method, knobs)
    close = df["close"].to_numpy(float)
    sig = tr.normal_move(close)
    ans = np.full(len(df), UNKNOWN, dtype=np.int8)
    ans[a:b] = answer_key(close[a:b], ap["swing"], ap["trend"], sig[a:b])
    lo = max(a, warm)
    s = _scores(det, ans, lo, b, 3600.0, df["time"].to_numpy(np.int64))
    d = det[lo:b]
    return {
        "trend_share_pct": _safe(100.0 * float(np.mean(d != SIDE))) if d.size else None,
        "gain_pts": s.get("gain_pts"),
        "trades": _quick_trade_sums(df["open"].to_numpy(float), close, det, warm, lo, b),
    }


def coin_flip(symbol, timeframe, start, end, params=None) -> dict:
    """Real coin vs FAKE_RUNS shuffled copies of the same period (Tune, or Check)."""
    params = params or {}
    method = params.get("method") or tr.DEFAULT_METHOD
    knobs = tr.method_params(method, params.get("knobs"))
    ap = _answer_params(params.get("answer"))
    check_start = int(params.get("check_start") or DEFAULT_CHECK_START)
    holdout_start = int(params.get("holdout_start") or DEFAULT_HOLDOUT_START)
    period = params.get("period") or "tune"
    runs = int(min(max(int(params.get("runs") or FAKE_RUNS), 5), 50))

    df, _ = _load(symbol, timeframe)
    times = df["time"].to_numpy(np.int64)
    b1 = int(np.searchsorted(times, check_start))
    b2 = int(np.searchsorted(times, holdout_start))
    a, b = (0, b1) if period == "tune" else (b1, b2)
    return {"period": period, **flip_frame(df, a, b, method, knobs, ap, runs)}


def flip_frame(df: pd.DataFrame, a: int, b: int, method: str, knobs: dict, ap: dict, runs: int) -> dict:
    """The coin-flip test on candles [a, b) of `df` (only df[:b] is ever read)."""
    times = df["time"].to_numpy(np.int64)
    if b - a < tr.VOL_WINDOW * 3:
        raise ValueError("Too few candles in this period for the coin-flip test.")

    real = _one_world(df.iloc[:b].reset_index(drop=True), a, b, method, knobs, ap)
    fakes = [_one_world(_shuffled(df, a, b, seed), a, b, method, knobs, ap) for seed in range(runs)]

    def _summary(get):
        vals = np.array([x for x in (get(f) for f in fakes) if x is not None], dtype=float)
        r = get(real)
        if r is None or vals.size == 0:
            return None
        return {"real": _safe(r), "fake_min": _safe(float(vals.min())), "fake_median": _safe(float(np.median(vals))),
                "fake_max": _safe(float(vals.max())), "real_beats": int(np.sum(r > vals)), "runs": int(vals.size)}

    return {
        "runs": runs,
        # first candle actually tested (the detector's warm-up comes off the Tune start)
        "start_time": int(times[min(max(a, tr.warmup_bars(method, knobs)), b - 1)]), "end_time": int(times[b - 1]),
        "trend_share": _summary(lambda w: w["trend_share_pct"]),
        "gain_pts": _summary(lambda w: w["gain_pts"]),
        "trades": {v: _summary(lambda w, v=v: w["trades"][v]["sum_pct"]) for v in VARIANTS},
        "real_trade_counts": {v: real["trades"][v]["n"] for v in VARIANTS},
    }


# --------------------------------------------------------------------------- #
# Part 2 — Live check (live part vs backtest part, candle by candle)
# --------------------------------------------------------------------------- #
def live_check_run(symbol, timeframe, start, end, params=None) -> dict:
    from services import live_check
    from services.strategies.regime_trend import RegimeTrendStrategy

    sp = strategy_params(params or {})
    res = live_check.check_strategy("regime_trend", symbol, timeframe, sp, bars=3000)
    need = int(RegimeTrendStrategy(sp).warmup_bars())
    res["history_needed"] = need
    res["history_note"] = (
        f"These settings need {need:,} candles of history to warm up, but a fresh live runner "
        f"starts with {LIVE_HISTORY:,}. Its first signals after a fresh start may differ."
        if need > LIVE_HISTORY else "")
    return res


# --------------------------------------------------------------------------- #
# Part 4 — what the AI coach may see about one setting
# --------------------------------------------------------------------------- #
def tune_eval(df: pd.DataFrame, method: str, knobs: dict | None, ap: dict, fwd: int = DEFAULT_FWD,
              with_predict: bool = True) -> dict:
    """Description score, quick trades (before costs) vs holding, and "does it predict?"
    for one setting on `df`. The coach passes ONLY Tune-period candles here, so Check
    and Holdout prices can't reach it."""
    n = len(df)
    if n < tr.VOL_WINDOW * 3:
        raise ValueError(f"Only {n} candles before the check period; too few to score.")
    times = df["time"].to_numpy(np.int64)
    close = df["close"].to_numpy(float)
    bar_sec = float(np.median(np.diff(times)))
    det, warm, k = tr.detect(df, method, knobs)
    ans = answer_key(close, ap["swing"], ap["trend"], tr.normal_move(close))
    s = _scores(det, ans, warm, n, bar_sec, times)
    q = _quick_trade_sums(df["open"].to_numpy(float), close, det, warm, warm, n)
    out = {
        "knobs": k, "start_time": int(times[min(warm, n - 1)]), "end_time": int(times[-1]),
        "candles": int(n - warm), "scores": s, "trades": q,
        "hold_pct": _safe((close[-1] / close[warm] - 1.0) * 100.0) if warm < n - 1 else None,
    }
    if with_predict:
        out["predict"] = _predict(det, close, warm, n, fwd)
    return out


# --------------------------------------------------------------------------- #
# Part 3 — Scorecard (one coin + timeframe per request)
# --------------------------------------------------------------------------- #
SCORECARD_HISTORY = 5000     # real candles kept before the Check period (indicators settle)


def _period_vs_fakes(df: pd.DataFrame, a: int, b: int, method: str, knobs: dict, runs: int) -> dict:
    """Quick trades on candles [a, b) of the real coin vs `runs` shuffled copies of
    [a, b). Candles before `a` are the real history the detector warms up on."""
    sub = df.iloc[:b].reset_index(drop=True)
    det, warm, _ = tr.detect(sub, method, knobs)
    lo = max(a, warm)
    times = sub["time"].to_numpy(np.int64)
    if b - lo < tr.VOL_WINDOW * 3:
        return {"too_few": True, "bars": int(max(0, b - lo))}
    o, c = sub["open"].to_numpy(float), sub["close"].to_numpy(float)
    real = _quick_trade_sums(o, c, det, warm, lo, b)
    fakes = []
    for seed in range(runs):
        f = _shuffled(sub, a, b, seed)
        fd, fw, _ = tr.detect(f, method, knobs)
        fakes.append(_quick_trade_sums(f["open"].to_numpy(float), f["close"].to_numpy(float), fd, fw, lo, b))
    out = {
        "start_time": int(times[lo]), "end_time": int(times[b - 1]), "bars": int(b - lo),
        "hold_pct": _safe((c[b - 1] / c[lo] - 1.0) * 100.0),
        "trend_share_pct": _safe(100.0 * float(np.mean(det[lo:b] != SIDE))),
    }
    for v in VARIANTS:
        vals = np.array([f[v]["sum_pct"] for f in fakes], dtype=float)
        r = real[v]["sum_pct"]
        out[v] = {"n": real[v]["n"], "sum_pct": r, "growth_pct": real[v]["growth_pct"],
                  "fake_median": _safe(float(np.median(vals))), "beats": int(np.sum(r > vals)), "runs": runs}
    return out


def scorecard_cell(symbol, timeframe, start, end, params=None) -> dict:
    """One scorecard cell: Tune and Check, real vs shuffled, before costs. The UI hides
    Check until the scorecard's check is revealed; the holdout is never touched."""
    params = params or {}
    method = params.get("method") or tr.DEFAULT_METHOD
    knobs = tr.method_params(method, params.get("knobs"))
    check_start = int(params.get("check_start") or DEFAULT_CHECK_START)
    holdout_start = int(params.get("holdout_start") or DEFAULT_HOLDOUT_START)
    if check_start >= holdout_start:
        raise ValueError("The check period must start before the holdout.")
    runs = int(min(max(int(params.get("runs") or FAKE_RUNS), 5), 50))

    df, broker = _load(symbol, timeframe)
    times = df["time"].to_numpy(np.int64)
    b1 = int(np.searchsorted(times, check_start))
    b2 = int(np.searchsorted(times, holdout_start))
    out = {"symbol": symbol, "timeframe": timeframe, "broker": broker,
           "first_time": int(times[0]), "last_time": int(times[-1])}
    out["tune"] = _period_vs_fakes(df, 0, b1, method, knobs, runs) if b1 > 0 else {"too_few": True, "bars": 0}
    # Check: keep only the last SCORECARD_HISTORY real candles before it (same for real
    # and fakes), so a 15m coin doesn't re-run 7 years of history 21 times.
    cut = max(0, b1 - max(SCORECARD_HISTORY, 4 * tr.warmup_bars(method, knobs)))
    out["check"] = (_period_vs_fakes(df.iloc[cut:b2].reset_index(drop=True), b1 - cut, b2 - cut, method, knobs, runs)
                    if b2 > b1 else {"too_few": True, "bars": 0})
    return out
