"""
Open Close Cross R5.1 — port of the TradingView strategy
"Open Close Cross Strategy R5.1 revised by JustUncleL" (//@version=3, original by JayRogers).

Plain-English rule set:

  1. Build a bigger timeframe = `mult` × the chart's (3 × 15m = 45m bars by default).
  2. On those bars draw two moving averages (SMMA 8 by default): one of the closes,
     one of the opens.
  3. Close line crosses ABOVE the open line → long.  Crosses BELOW → short.
     Always in the market after the first cross: each cross is a flip.
     `sides` = the Pine's "trades to take": long only = long on a cross up, flat on a
     cross down (and the mirror for short only).

⚠ The Pine looks into the future in its own backtest.
  It reads the bigger timeframe with security(..., lookahead_on) on the CURRENT bar, so
  on historical bars every 15m bar is handed the FINAL value of its 45m bar, which isn't
  known until that bar ends (up to 30 minutes later). Live, the same line moves as the bar
  forms ("repaints"). So the TradingView Strategy Tester trades on information a live
  alert never has. `mode` picks which one to simulate:
    - "live"  (default, honest): every bar sees the bigger bar as it stood at that bar's
               close. This is exactly what the TradingView alert fires on live, and it
               is what on_candle() always does.
    - "pine"  copies the TradingView backtest, look-ahead included. Use it only to compare
               with TradingView's numbers and see how much of the edge is the cheat.
  With mult = 1 (the Pine's "Use Alternate Resolution" off) the two modes are identical.
  delay ≥ 1 is the author's non-repainting fix (it uses the last COMPLETED bigger bar).

Faithfulness notes:
  - Bigger-timeframe bars restart every UTC day for intraday charts (TradingView's
    session-anchored intraday bars; 45m, 3m, 15m, 3h all divide the day evenly).
    Daily-and-up charts use plain multiples since 1970.
  - All 12 MA types are ported. EMA-type MAs are seeded with an SMA (Pine's ta.ema);
    the seed only touches the first bars. ALMA uses the unfloored offset (built-in alma).
  - Stop loss / target points are left out (both 0 = off in the Pine's defaults), and so is
    the "last 10,000 bars" limit (QuantLab uses all history).
  - Fill model = QuantLab honest mode (Pine process_orders_on_close = false):
    signal on the bar's close, fill at the next bar's open.
  - The Pine sizes 10% of equity per trade, so risk_pct defaults to 10.
"""
from __future__ import annotations

import math
from typing import Union

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from .base import Strategy, StrategyMeta, ParamSpec, ParamType, Signal, OverlaySpec
from .ann_strategy_v2 import flip_columns, live_flip

LIVE_BUF = 1000      # live: chart bars kept to rebuild the bigger-timeframe lines

MA_TYPES = ["SMA", "EMA", "DEMA", "TEMA", "WMA", "VWMA", "SMMA", "HullMA",
            "LSMA", "ALMA", "SSMA", "TMA"]
_MA_OPTIONS = [{"value": v, "label": v} for v in MA_TYPES]
_MODES = [
    {"value": "live", "label": "Live (honest)"},
    {"value": "pine", "label": "Pine backtest (look-ahead)"},
]


# ---------------------------------------------------------------------------
# Moving averages (Pine v3 equivalents; NaN in → NaN out, leading NaNs allowed)
# ---------------------------------------------------------------------------

def _sma(x, n):
    return pd.Series(x).rolling(n).mean().to_numpy()


def _window(x, w):
    """Weighted window sum, w[0] = oldest bar. NaN if any bar in the window is NaN."""
    out = np.full(len(x), np.nan)
    n = len(w)
    if len(x) >= n:
        out[n - 1:] = sliding_window_view(x, n) @ w
    return out


def _ema_alpha(x, n, alpha):
    """NaN until n valid values, seeded with their SMA, then alpha*x + (1-alpha)*prev."""
    out = np.full(len(x), np.nan)
    valid = np.flatnonzero(~np.isnan(x))
    if len(valid) == 0 or len(x) - valid[0] < n:
        return out
    s = valid[0] + n - 1
    seeded = np.full(len(x), np.nan)
    seeded[s] = x[valid[0]:s + 1].mean()
    seeded[s + 1:] = x[s + 1:]
    return pd.Series(seeded).ewm(alpha=alpha, adjust=False, ignore_na=True).mean().to_numpy()


def _ema(x, n):
    return _ema_alpha(x, n, 2.0 / (n + 1))


def _wma(x, n):
    w = np.arange(1, n + 1, dtype=float)
    return _window(x, w / w.sum())


def _linreg_w(n, offset):
    """Weights that give linreg(src, n, offset): the fitted line's value n-1-offset bars
    after the oldest bar of the window."""
    if n == 1:
        return np.array([1.0])
    j = np.arange(n, dtype=float)
    xb = j.mean()
    return 1.0 / n + (j - xb) * ((n - 1 - offset) - xb) / ((j - xb) ** 2).sum()


def _alma_w(n, offset, sigma):
    m = offset * (n - 1)
    s = n / sigma if sigma > 0 else math.inf
    w = np.exp(-((np.arange(n) - m) ** 2) / (2 * s * s))
    return w / w.sum()


def _ssma(x, n):
    """Ehlers SuperSmoother exactly as the Pine writes it (nz() zero-starts)."""
    a1 = math.exp(-1.414 * 3.14159 / n)
    c2 = 2 * a1 * math.cos(1.414 * 3.14159 / n)
    c3 = -a1 * a1
    c1 = 1 - c2 - c3
    out = np.empty(len(x))
    p1 = p2 = prev_src = 0.0
    for i, xi in enumerate(x.tolist()):
        v = c1 * (xi + prev_src) / 2 + c2 * p1 + c3 * p2
        out[i] = v
        p2, p1 = p1, (v if v == v else 0.0)
        prev_src = xi if xi == xi else 0.0
    return out


def ma(kind, x, vol, n, off_sig, off_alma):
    """The Pine's variant(): one of 12 moving averages of x (vol is only used by VWMA)."""
    x = np.asarray(x, dtype=float)
    n = max(1, int(n))
    with np.errstate(invalid="ignore", divide="ignore"):
        if kind == "EMA":
            return _ema(x, n)
        if kind == "DEMA":
            e1 = _ema(x, n)
            return 2 * e1 - _ema(e1, n)
        if kind == "TEMA":
            e1 = _ema(x, n)
            e2 = _ema(e1, n)
            return 3 * (e1 - e2) + _ema(e2, n)
        if kind == "WMA":
            return _wma(x, n)
        if kind == "VWMA":
            vol = np.asarray(vol, dtype=float)
            return _sma(x * vol, n) / _sma(vol, n)
        if kind == "SMMA":
            return _ema_alpha(x, n, 1.0 / n)
        if kind == "HullMA":
            half = max(1, n // 2)                       # Pine v3 int / int truncates
            sq = max(1, int(math.floor(math.sqrt(n) + 0.5)))
            return _wma(2 * _wma(x, half) - _wma(x, n), sq)
        if kind == "LSMA":
            return _window(x, _linreg_w(n, int(off_sig)))
        if kind == "ALMA":
            return _window(x, _alma_w(n, float(off_alma), float(off_sig)))
        if kind == "TMA":
            return _sma(_sma(x, n), n)
        if kind == "SSMA":
            return _ssma(x, n)
        return _sma(x, n)


def _newest_weight(kind, n, off_sig, off_alma):
    """How much the newest bar's value moves the MA (all types but VWMA are linear in
    their input, so a developing bar = final MA + weight × (developing − final))."""
    m = 20 * max(1, int(n)) + 20
    z = np.zeros(m)
    z[-1] = 1.0
    return float(ma(kind, z, np.ones(m), n, off_sig, off_alma)[-1])


# ---------------------------------------------------------------------------
# Bigger-timeframe bars
# ---------------------------------------------------------------------------

def bar_seconds(t) -> int:
    t = np.asarray(t, dtype="int64")
    return int(np.median(np.diff(t))) if len(t) > 1 else 60


def htf_ids(t, bar_sec: int, mult: int):
    """Bigger-bar number per chart bar. Intraday: restarts every UTC day."""
    t = np.asarray(t, dtype="int64")
    length = bar_sec * mult
    if bar_sec < 86_400:
        per_day = -(-86_400 // length)
        return (t // 86_400) * per_day + (t % 86_400) // length
    return t // length


def _htf(df: pd.DataFrame, mult: int, bar_sec: int):
    """(HTF open, HTF close, HTF volume, inverse index chart→HTF, chart volume cumsum in bar).
    A bar still forming at the end of df is aggregated as it stands (= developing)."""
    pid = htf_ids(df["time"].to_numpy(), bar_sec, mult)
    _, inv = np.unique(pid, return_inverse=True)
    g = pd.DataFrame({
        "k": inv,
        "o": df["open"].to_numpy(dtype=float),
        "c": df["close"].to_numpy(dtype=float),
        "v": df["volume"].to_numpy(dtype=float),
    })
    H = g.groupby("k", sort=True).agg(o=("o", "first"), c=("c", "last"), v=("v", "sum"))
    cum_v = g.groupby("k")["v"].cumsum().to_numpy()
    return H["o"].to_numpy(), H["c"].to_numpy(), H["v"].to_numpy(), inv, cum_v


def _shift(x, d):
    if d <= 0:
        return x
    out = np.full(len(x), np.nan)
    out[d:] = x[:-d]
    return out


def occ_lines(df: pd.DataFrame, p: dict, mode: str = None):
    """Per chart bar: (close line, open line) as the strategy sees them at that bar's close."""
    mode = mode or p["mode"]
    mult = max(1, int(p["mult"]))
    d = max(0, int(p["delay"]))
    kind, n = p["ma_type"], int(p["ma_len"])
    sig, alma_off = float(p["offset_sigma"]), float(p["offset_alma"])

    Ho, Hc, Hv, inv, cum_v = _htf(df, mult, bar_seconds(df["time"].to_numpy()))
    xc, xo = _shift(Hc, d), _shift(Ho, d)
    close_final = ma(kind, xc, Hv, n, sig, alma_off)
    open_final = ma(kind, xo, Hv, n, sig, alma_off)

    if mode == "pine" or mult == 1:
        return close_final[inv], open_final[inv]

    # Honest: the bigger bar as it stood at each chart bar's close. Its open is known
    # from its first chart bar; only its close (and, for VWMA, its volume) still move.
    chart_c = df["close"].to_numpy(dtype=float)
    if kind == "VWMA":
        if n <= 1:
            pv_prev = v_prev = 0.0
        else:
            pv_prev_c = pd.Series(xc * Hv).rolling(n - 1).sum().shift(1).to_numpy()[inv]
            pv_prev_o = pd.Series(xo * Hv).rolling(n - 1).sum().shift(1).to_numpy()[inv]
            v_prev = pd.Series(Hv).rolling(n - 1).sum().shift(1).to_numpy()[inv]
        if n <= 1:
            pv_prev_c = pv_prev_o = pv_prev
        src_c = chart_c if d == 0 else xc[inv]
        with np.errstate(invalid="ignore", divide="ignore"):
            cs = (pv_prev_c + src_c * cum_v) / (v_prev + cum_v)
            os_ = (pv_prev_o + xo[inv] * cum_v) / (v_prev + cum_v)
        return cs, os_

    cs = close_final[inv]
    if d == 0:
        cs = cs + _newest_weight(kind, n, sig, alma_off) * (chart_c - Hc[inv])
    return cs, open_final[inv]


def _cross_bias(cs, os_):
    """+1 on a cross up, -1 on a cross down, NaN otherwise (Pine crossover/crossunder)."""
    with np.errstate(invalid="ignore"):
        pc = np.concatenate([[np.nan], cs[:-1]])
        po = np.concatenate([[np.nan], os_[:-1]])
        up = (cs > os_) & (pc <= po)
        dn = (cs < os_) & (pc >= po)
    return np.where(up, 1.0, np.where(dn, -1.0, np.nan))


# ---------------------------------------------------------------------------
# Strategy
# ---------------------------------------------------------------------------

class OpenCloseCross(Strategy):
    PARAM_SCHEMA = [
        ParamSpec("mode", ParamType.SELECT, "live", group="Signal", options=_MODES,
                  description="Live (honest) = each bar sees only what existed at its close, "
                              "exactly what the alert sends live. Pine backtest = TradingView's "
                              "Strategy Tester, which peeks at the end of the bigger bar. Live "
                              "trading always behaves like Live (honest)."),
        ParamSpec("mult", ParamType.INT, 3, min=1, max=20, step=1, group="Signal",
                  description="Bigger timeframe = this × the chart's (3 on 15m = 45m bars). "
                              "1 = off (the Pine's 'Use Alternate Resolution' unchecked)."),
        ParamSpec("ma_type", ParamType.SELECT, "SMMA", group="Signal", options=_MA_OPTIONS,
                  description="Which moving average draws the open and close lines."),
        ParamSpec("ma_len", ParamType.INT, 8, min=1, max=200, step=1, group="Signal",
                  description="Moving average length, in bigger-timeframe bars."),
        ParamSpec("offset_sigma", ParamType.FLOAT, 6.0, min=0.0, max=50.0, step=1.0, group="Signal",
                  description="LSMA: how many bars back the line is read. ALMA: sigma (smoothness)."),
        ParamSpec("offset_alma", ParamType.FLOAT, 0.85, min=0.0, max=1.0, step=0.01, group="Signal",
                  description="ALMA only: 0 = weight the oldest bars, 1 = weight the newest."),
        ParamSpec("delay", ParamType.INT, 0, min=0, max=10, step=1, group="Signal",
                  description="Use the bigger bars from this many bars ago. 1+ = the author's "
                              "non-repainting fix (only completed bars)."),
        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": True}, group="Direction",
                  description="Both on = the Pine's BOTH (always in, flips). One side on = that "
                              "side only, flat on the opposite cross. Both off = NONE."),
        ParamSpec("risk_pct", ParamType.FLOAT, 10.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Position size as % of equity (the Pine uses 10%)."),
    ]

    META = StrategyMeta(
        id="open_close_cross_r51",
        name="Open Close Cross R5.1",
        description=("Port of JustUncleL's Open Close Cross: on a bigger timeframe (3x the chart), "
                     "a moving average of closes crossing one of opens flips long/short. Defaults "
                     "to the honest mode; TradingView's own backtest peeks ahead."),
        schema=PARAM_SCHEMA,
        guide=(
            "Builds bigger candles (3 of your chart's candles each, so 45 minutes on a 15m chart), "
            "then draws two smoothed lines on them: one through the closes, one through the opens. "
            "When closes start running above opens, buyers are in control.\n\n"
            "- Buys (long) when: the close line crosses above the open line.\n"
            "- Sells short when: the close line crosses below the open line.\n"
            "- Closes the trade when: the lines cross the other way. With both sides on, it closes "
            "and flips on the same bar, so it is always in the market.\n"
            "- Stop loss: none.\n\n"
            "Good to know: TradingView's backtest of this script peeks at how the bigger candle "
            "ends before it has ended, so its results look better than live trading can be. "
            "Mode 'Live (honest)' shows what the alert really sends; 'Pine backtest' copies "
            "TradingView so you can measure the gap. Delay 1+ removes the peek at the cost of "
            "reacting one bigger candle later."
        ),
    )

    OVERLAYS = [
        OverlaySpec("occ_close", "Close line", from_column="occ_close", color="#22c55e", line_width=2),
        OverlaySpec("occ_open", "Open line", from_column="occ_open", color="#ef4444", line_width=2),
    ]

    def warmup_bars(self) -> int:
        return LIVE_BUF

    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        cs, os_ = occ_lines(out, self.p)
        out["occ_close"] = cs
        out["occ_open"] = os_
        out = flip_columns(out, _cross_bias(cs, os_), self.p["sides"])
        out["stop_price"] = np.nan
        return out

    def on_candle(self, candle: dict, state: dict) -> Union[Signal, list[Signal], None]:
        """Always honest: the bigger bar is rebuilt from the buffer, the forming one as it
        stands now — what TradingView computes live at each bar close."""
        if not bool(candle.get("isClosed", False)):
            return None
        p = self.p
        t = int(candle["time"])
        buf = state.setdefault("buf", [])
        buf.append([t, float(candle["open"]), float(candle["close"]),
                    float(candle.get("volume") or 0.0)])
        if len(buf) > LIVE_BUF:
            del buf[0]

        df = pd.DataFrame(buf, columns=["time", "open", "close", "volume"])
        Ho, Hc, Hv, _, _ = _htf(df, max(1, int(p["mult"])), bar_seconds(df["time"].to_numpy()))
        d = max(0, int(p["delay"]))
        args = (int(p["ma_len"]), float(p["offset_sigma"]), float(p["offset_alma"]))
        cs = float(ma(p["ma_type"], _shift(Hc, d), Hv, *args)[-1])
        os_ = float(ma(p["ma_type"], _shift(Ho, d), Hv, *args)[-1])

        prev = state.get("prev_lines")
        bias = None
        if prev and prev[0] is not None and prev[1] is not None:
            if cs > os_ and prev[0] <= prev[1]:
                bias = 1
            elif cs < os_ and prev[0] >= prev[1]:
                bias = -1
        state["prev_lines"] = [cs if cs == cs else None, os_ if os_ == os_ else None]
        return live_flip(state, bias, p["sides"], t, float(candle["close"]), "occ_cross")
