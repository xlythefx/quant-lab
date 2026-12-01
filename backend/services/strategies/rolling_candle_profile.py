"""
Rolling Candle Profile V1 — port of the TradingView strategy
"Rolling Candle Profile Strategy (Zeiierman)" (//@version=6, CC BY-NC-SA 4.0).

Plain-English rule set:

  1. An anchor line (EMA 21 by default) is drawn under/over price.
  2. Each candle is scored for buying vs selling "pressure" from its shape only (no order
     book): how far it closed vs the last close, body direction, where it closed in its
     range, follow-through vs the previous move, and wick rejections.
  3. The gap between the anchor and the candle's body is cut into 12 bands. Each band
     collects the pressure of the last ~60 candles whose prices sat near it (older candles
     fade fast: half weight every 3 bars). A band is "coloured" when it has enough activity
     and leans clearly one way.
  4. BUY  = close above a RISING anchor, at least `min_bands` coloured bands, more buy bands
            than sell bands, and the coloured bands lean buy by at least `sig_dom`.
     SELL = the mirror image (close below a falling anchor, lean sell).
     A signal fires only on the bar it first becomes true, and at most once every
     `sig_gap` bars per side.
  5. Strategy: BUY opens/adds a long (up to `pyramiding` tranches); SELL closes the whole
     long. With shorts on, SELL opens/adds a short and BUY closes it. No stop loss.

Faithfulness notes vs the Pine:
  - Only the chart-timeframe pressure path is ported. The Pine default ("Manual" with an
    empty timeframe = the chart's own) never uses intrabar data, so defaults match.
  - syminfo.mintick is estimated from the decimals of the most recent 1,000 bars. It only
    matters on zero-range candles and for the "anchor too close to body" check.
  - Fill model = QuantLab honest mode (signal at the bar's close, fill at the next open),
    which is the Pine's process_orders_on_close = false.
  - The Pine only computes its last 2,500 bars (calc_bars_count); QuantLab uses all history.
"""
from __future__ import annotations

from typing import Union

import numpy as np
import pandas as pd

from .base import Strategy, StrategyMeta, ParamSpec, ParamType, Signal, OverlaySpec

BANDS = 12
LOOKBACK = 60                       # bars of pressure history feeding each band
AGE_DECAY = 0.5 ** (1.0 / 3)        # half weight every 3 bars
LIVE_BUF = 1000                     # live: bars kept to recompute the indicators

_ANCHORS = [{"value": v, "label": v} for v in ("EMA", "SMA", "VWMA", "VWAP", "Donchian Mid")]
_PRESS = [{"value": v, "label": v} for v in ("Price Pressure", "Volume Delta", "Hybrid")]


# ---------------------------------------------------------------------------
# Pine-equivalent helpers
# ---------------------------------------------------------------------------

def _clip(x, lo, hi):
    return np.minimum(hi, np.maximum(lo, x))


def _pine_ema(x: np.ndarray, length: int) -> np.ndarray:
    """ta.ema: NaN for the first length-1 bars, seeded with the SMA, then the EMA recursion."""
    n = len(x)
    out = np.full(n, np.nan)
    if n < length:
        return out
    seeded = np.full(n, np.nan)
    seeded[length - 1] = x[:length].mean()
    seeded[length:] = x[length:]
    return pd.Series(seeded).ewm(alpha=2.0 / (length + 1), adjust=False, ignore_na=True).mean().to_numpy()


def estimate_mintick(df: pd.DataFrame) -> float:
    """Price step: the fewest decimals that express every recent OHLC price."""
    tail = df[["open", "high", "low", "close"]].tail(1000).to_numpy(dtype=float).ravel()
    tail = tail[np.isfinite(tail)]
    if len(tail) == 0:
        return 0.01
    for d in range(0, 11):
        s = tail * (10.0 ** d)
        if np.all(np.abs(s - np.round(s)) < 1e-6 * np.maximum(1.0, np.abs(s)) + 1e-9):
            return 10.0 ** (-d)
    return 1e-10


def _anchor(df: pd.DataFrame, kind: str, length: int) -> np.ndarray:
    close = df["close"].to_numpy(dtype=float)
    base_ema = _pine_ema(close, length)
    if kind == "SMA":
        return df["close"].rolling(length).mean().to_numpy()
    if kind == "VWMA":
        pv = (df["close"] * df["volume"]).rolling(length).mean()
        vv = df["volume"].rolling(length).mean().replace(0, np.nan)
        v = (pv / vv).to_numpy()
        return np.where(np.isnan(v), base_ema, v)
    if kind == "VWAP":
        # ta.vwap(hlc3): resets every UTC day (Binance's session).
        hlc3 = (df["high"] + df["low"] + df["close"]) / 3.0
        day = (df["time"].astype("int64") // 86400)
        pv = (hlc3 * df["volume"]).groupby(day).cumsum()
        vv = df["volume"].groupby(day).cumsum().replace(0, np.nan)
        v = (pv / vv).to_numpy()
        return np.where(np.isnan(v), base_ema, v)
    if kind == "Donchian Mid":
        hi = df["high"].rolling(length).max().shift(1)
        lo = df["low"].rolling(length).min().shift(1)
        return ((hi + lo) * 0.5).to_numpy()
    return base_ema


def _features(df: pd.DataFrame, p: dict, mt: float) -> dict:
    """Per-bar pressure + corridor geometry (the Pine's chart-timeframe path)."""
    o = df["open"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    vol = df["volume"].to_numpy(dtype=float)
    n = len(c)
    mode = p["press_mode"]
    is_price = mode == "Price Pressure"
    is_hybrid = mode == "Hybrid"
    hlc3 = (h + l + c) / 3.0

    prev_c = np.empty(n); prev_c[0] = o[0]; prev_c[1:] = c[:-1]           # nz(close[1], open)
    prior_travel = np.zeros(n); prior_travel[2:] = c[1:-1] - c[:-2]       # nz(close[1]-close[2])

    r = np.maximum(h - l, mt)
    directional = _clip((c - o) / r, -1.0, 1.0)
    impulse = np.abs(directional)
    travel = _clip((c - prev_c) / r, -1.5, 1.5)
    close_loc = _clip((2.0 * c - h - l) / r, -1.0, 1.0)
    response = _clip(0.55 * travel + 0.25 * directional + 0.20 * close_loc, -1.5, 1.5)
    force = np.abs(response)
    pr = prior_travel * response
    cont = np.where(pr > 0, 1.45, np.where(pr < 0, 0.55, 1.0))
    raw_v = np.where(np.nan_to_num(vol) > 0, vol, 1.0)
    v = raw_v * (0.65 + force * 0.70) if is_hybrid else raw_v
    flow_dir = _clip(0.45 * directional + 0.55 * response, -1.0, 1.0) if is_hybrid else directional
    body_lo = np.minimum(o, c)
    body_hi = np.maximum(o, c)
    low_w = np.maximum(0.0, body_lo - l) / r
    high_w = np.maximum(0.0, h - body_hi) / r

    if is_price:
        buy = np.maximum(response, 0) * (1 + force * 1.25) * cont * 2.0
        sell = np.maximum(-response, 0) * (1 + force * 1.25) * cont * 2.0
        low_rej = low_w * (0.35 + 1.20 * np.maximum(response, 0))
        high_rej = high_w * (0.35 + 1.20 * np.maximum(-response, 0))
        stall = (1.0 - _clip(force, 0.0, 1.0)) * 0.20
        b_px = c * 0.70 + h * 0.30
        s_px = c * 0.70 + l * 0.30
        total = buy + sell + low_rej + high_rej + stall
    else:
        buy = v * (1 + flow_dir) * 0.5
        sell = v * (1 - flow_dir) * 0.5
        low_rej = v * low_w
        high_rej = v * high_w
        stall = v * (1 - impulse)
        b_px = hlc3 * 0.75 + h * 0.25 if is_hybrid else hlc3
        s_px = hlc3 * 0.75 + l * 0.25 if is_hybrid else hlc3
        total = v

    buy_ctr = np.where(buy > 0, b_px, hlc3)
    sell_ctr = np.where(sell > 0, s_px, hlc3)
    low_ctr = np.where(low_rej > 0, (l + body_lo) * 0.5, l)
    high_ctr = np.where(high_rej > 0, (h + body_hi) * 0.5, h)
    stall_ctr = hlc3

    baseline = _pine_ema(total, 55)
    base_nz = np.where(np.isnan(baseline), total, baseline)
    with np.errstate(divide="ignore", invalid="ignore"):
        flow_scale = np.where(total > 0, np.minimum(1.0, np.maximum(base_nz, 1e-6) * 20.0 / total), 1.0)

    anchor = _anchor(df, p["anchor_type"], int(p["anchor_len"]))
    with np.errstate(invalid="ignore"):
        edge = np.where(anchor < body_lo, body_lo, np.where(anchor > body_hi, body_hi, np.nan))
        ready = ((np.arange(n) >= max(int(p["anchor_len"]) + 2, 62)) & ~np.isnan(edge)
                 & (np.abs(edge - anchor) > 2 * mt))
    prev_anchor = np.empty(n); prev_anchor[0] = np.nan; prev_anchor[1:] = anchor[:-1]
    with np.errstate(invalid="ignore"):
        rising = ~np.isnan(prev_anchor) & (anchor > prev_anchor)
        falling = ~np.isnan(prev_anchor) & (anchor < prev_anchor)

    base_w = np.maximum(h - l, mt) * float(p["px_width"])
    return {
        "c": c, "anchor": anchor, "edge": edge, "ready": ready, "rising": rising, "falling": falling,
        "buy": buy * flow_scale, "sell": sell * flow_scale, "low_rej": low_rej * flow_scale,
        "high_rej": high_rej * flow_scale, "stall": stall * flow_scale,
        "buy_ctr": buy_ctr, "sell_ctr": sell_ctr, "low_ctr": low_ctr, "high_ctr": high_ctr,
        "stall_ctr": stall_ctr, "base_w": base_w, "base_wick_w": base_w * 0.6,
        "vol_base": np.maximum(1e-6, base_nz), "is_price": is_price,
    }


def _kernel(here, center, inv_w):
    q = 1.0 - np.abs(here - center) * inv_w
    return np.where(q <= 0.0, 0.0, q * q * (3.0 - 2.0 * q))


def _profile(F: dict, rows: np.ndarray, p: dict, mt: float):
    """The 12-band rolling profile at the given bar indices (all must be `ready`, ≥ 59).
    Returns (vis_bands, buy_bands, sell_bands, prof_buy, prof_sell), one value per row."""
    m = len(rows)
    if m == 0:
        z = np.zeros(0)
        return z, z, z, z, z
    is_price = F["is_price"]
    wick_w = float(p["wick_w"])
    anchor = F["anchor"][rows]
    dist = (F["edge"][rows] - anchor) / BANDS
    here = anchor[:, None] + dist[:, None] * (np.arange(BANDS) + 0.5)[None, :]
    min_w = np.abs(dist) * (1.15 if is_price else 1.8)
    min_wick_w = np.abs(dist) * (1.00 if is_price else 1.3)
    buy_f = np.zeros((m, BANDS)); sell_f = np.zeros((m, BANDS)); stress_f = np.zeros((m, BANDS))
    age = 1.0
    for k in range(LOOKBACK):
        j = rows - k
        inv_w = (1.0 / np.maximum(np.maximum(F["base_w"][j], min_w), mt))[:, None]
        inv_wk = (1.0 / np.maximum(np.maximum(F["base_wick_w"][j], min_wick_w), mt))[:, None]
        buy_f += (F["buy"][j] * age)[:, None] * _kernel(here, F["buy_ctr"][j][:, None], inv_w)
        sell_f += (F["sell"][j] * age)[:, None] * _kernel(here, F["sell_ctr"][j][:, None], inv_w)
        buy_f += (wick_w * F["low_rej"][j] * age)[:, None] * _kernel(here, F["low_ctr"][j][:, None], inv_wk)
        sell_f += (wick_w * F["high_rej"][j] * age)[:, None] * _kernel(here, F["high_ctr"][j][:, None], inv_wk)
        stress_f += (F["stall"][j] * age)[:, None] * _kernel(here, F["stall_ctr"][j][:, None], inv_w)
        age *= AGE_DECAY
    total = buy_f + sell_f
    with np.errstate(divide="ignore", invalid="ignore"):
        imb = np.where(total > 0, _clip((buy_f - sell_f) / total * 3.0, -1.0, 1.0), 0.0)
    activity = _clip(total / (F["vol_base"][rows] * (0.80 if is_price else 2.0))[:, None], 0.0, 1.0)
    if is_price:
        vis = (activity >= 0.08) & (np.abs(imb) >= 0.14)
    else:
        alpha = np.floor(_clip(60.0 - float(p["brightness"]) * 21.0 - 22.0 * activity
                               - 12.0 * np.abs(imb), 4.0, 76.0) + 0.5)
        alpha = np.where(activity < 0.08, 76.0, alpha)
        vis = alpha < 8
    vis_n = vis.sum(axis=1)
    buy_n = (vis & (imb > 0.03)).sum(axis=1)
    sell_n = (vis & (imb < -0.03)).sum(axis=1)
    prof_buy = np.where(vis, buy_f, 0.0).sum(axis=1)
    prof_sell = np.where(vis, sell_f, 0.0).sum(axis=1)
    return vis_n, buy_n, sell_n, prof_buy, prof_sell


def _align(F: dict, p: dict, mt: float, rows: np.ndarray):
    """buyAlign / sellAlign at the given bar indices (False where the Pine can't signal)."""
    c, anchor = F["c"], F["anchor"]
    with np.errstate(invalid="ignore"):
        cand = (F["ready"][rows] & ((F["rising"][rows] & (c[rows] > anchor[rows]))
                                    | (F["falling"][rows] & (c[rows] < anchor[rows]))))
    buy = np.zeros(len(rows), dtype=bool)
    sell = np.zeros(len(rows), dtype=bool)
    idx = np.nonzero(cand)[0]
    for s in range(0, len(idx), 20000):          # chunks keep memory small on long histories
        part = idx[s:s + 20000]
        r = rows[part]
        vis_n, buy_n, sell_n, pb, ps = _profile(F, r, p, mt)
        tot = pb + ps
        with np.errstate(divide="ignore", invalid="ignore"):
            bias = np.where(tot > 0, (pb - ps) / tot, 0.0)
        has = (vis_n >= int(p["min_bands"])) & (tot > 0)
        dom = float(p["sig_dom"])
        buy[part] = has & (c[r] > anchor[r]) & F["rising"][r] & (bias >= dom) & (buy_n > sell_n)
        sell[part] = has & (c[r] < anchor[r]) & F["falling"][r] & (bias <= -dom) & (sell_n > buy_n)
    return buy, sell


# ---------------------------------------------------------------------------
# Strategy
# ---------------------------------------------------------------------------

class RollingCandleProfileV1(Strategy):
    PARAM_SCHEMA = [
        ParamSpec("anchor_type", ParamType.SELECT, "EMA", group="Anchor", options=_ANCHORS,
                  description="The line the pressure corridor is measured from."),
        ParamSpec("anchor_len", ParamType.INT, 21, min=5, max=200, step=1, group="Anchor",
                  description="Bars in the anchor's average (unused by VWAP)."),
        ParamSpec("press_mode", ParamType.SELECT, "Price Pressure", group="Pressure", options=_PRESS,
                  description="Price Pressure = candle shape only. Volume Delta = volume split by "
                              "candle direction. Hybrid = both. None of them is real order flow."),
        ParamSpec("px_width", ParamType.FLOAT, 0.01, min=0.01, max=2.0, step=0.05, group="Pressure",
                  description="How wide each candle's pressure spreads across the bands. Lower = "
                              "sharper pockets."),
        ParamSpec("wick_w", ParamType.FLOAT, 0.85, min=0.0, max=2.5, step=0.05, group="Pressure",
                  description="How much wick rejections count (a long lower wick = buyers stepping in)."),
        ParamSpec("brightness", ParamType.FLOAT, 3.0, min=0.5, max=3.0, step=0.1, group="Pressure",
                  description="Only matters for Volume Delta / Hybrid: lower = fewer bands count as "
                              "coloured, so fewer signals. No effect on Price Pressure."),
        ParamSpec("sig_dom", ParamType.FLOAT, 0.25, min=0.05, max=0.95, step=0.05, group="Signals",
                  description="How strongly the coloured bands must lean one way (0.25 = buy pressure "
                              "at least 62.5% of the total)."),
        ParamSpec("min_bands", ParamType.INT, 7, min=1, max=12, step=1, group="Signals",
                  description="Coloured bands needed (of 12) before a signal can fire. Lower = earlier, "
                              "more signals."),
        ParamSpec("sig_gap", ParamType.INT, 6, min=1, max=40, step=1, group="Signals",
                  description="Minimum bars between two BUYs (or two SELLs)."),
        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": False}, group="Direction",
                  description="Long-only by default (like the Pine). A side that is off still gets "
                              "closed by the opposite signal."),
        ParamSpec("pyramiding", ParamType.INT, 3, min=1, max=10, step=1, group="Risk",
                  description="Max stacked entries per side. Each new BUY adds a tranche; SELL closes "
                              "them all. The Pine uses 3."),
        ParamSpec("risk_pct", ParamType.FLOAT, 10.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Each tranche's size as % of equity (the Pine puts $10,000 of $100,000 "
                              "into each entry = 10%)."),
    ]

    META = StrategyMeta(
        id="rolling_candle_profile_v1",
        name="Rolling Candle Profile V1",
        description=("Port of Zeiierman's Rolling Candle Profile: buys when recent candles show "
                     "clear buying pressure above a rising EMA, sells the position on the opposite "
                     "signal. Long-only by default."),
        schema=PARAM_SCHEMA,
        guide=(
            "Scores every candle for buying or selling pressure from its shape (close vs last close, "
            "body, where it closed, wicks), then checks whether that pressure piles up in the gap "
            "between price and a rising average line.\n\n"
            "- Buys (long) when: price closes above a rising EMA 21, and at least 7 of the 12 bands "
            "between the EMA and the candle are coloured, mostly green, leaning buy by 25% or more. "
            "Fires only on the first bar this becomes true, and at most once every 6 bars.\n"
            "- Adds to the position when: another BUY fires while long, up to 3 entries.\n"
            "- Closes the trade when: the mirror SELL signal fires (price below a falling EMA with "
            "selling pressure). All entries close together.\n"
            "- Stop loss: none.\n\n"
            "Good to know: this is a port of a TradingView script. TradingView only runs it on the "
            "last 2,500 candles, so its own backtest covers a few weeks (15m) or months (1h). Shorts "
            "are off by default."
        ),
    )

    OVERLAYS = [
        OverlaySpec("anchor", "Anchor", from_column="anchor", color="#00EFB4", line_width=2),
    ]

    def warmup_bars(self) -> int:
        return LIVE_BUF

    def reset_position(self, state: dict) -> None:
        state["pos"] = 0
        state["count"] = 0

    # ---- backtest --------------------------------------------------------
    def signals(self, df: pd.DataFrame):
        """(features, buy_sig, sell_sig) — the Pine's one-bar BUY / SELL pulses."""
        p = self.p
        mt = estimate_mintick(df)
        F = _features(df, p, mt)
        n = len(df)
        buy_al, sell_al = _align(F, p, mt, np.arange(n))
        gap = int(p["sig_gap"])
        buy_sig = np.zeros(n, dtype=bool)
        sell_sig = np.zeros(n, dtype=bool)
        last_b = last_s = None
        for i in np.nonzero(buy_al | sell_al)[0]:
            if buy_al[i] and not (i > 0 and buy_al[i - 1]) and (last_b is None or i - last_b >= gap):
                buy_sig[i] = True
                last_b = i
            if sell_al[i] and not (i > 0 and sell_al[i - 1]) and (last_s is None or i - last_s >= gap):
                sell_sig[i] = True
                last_s = i
        return F, buy_sig, sell_sig

    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.p
        out = df.copy()
        F, buy_sig, sell_sig = self.signals(out)
        go_long = bool(p["sides"].get("long", True))
        go_short = bool(p["sides"].get("short", False))
        cond_long = buy_sig & go_long
        cond_short = sell_sig & go_short

        # One-shot markers (the engine trades from cond_* / bar_exit_* below).
        n = len(out)
        entry_long = np.zeros(n, bool); entry_short = np.zeros(n, bool)
        exit_long = np.zeros(n, bool); exit_short = np.zeros(n, bool)
        pos, cnt, cap = 0, 0, max(1, int(p["pyramiding"]))
        for i in np.nonzero(buy_sig | sell_sig)[0]:
            if buy_sig[i]:
                if pos == -1:
                    exit_short[i] = True; pos, cnt = 0, 0
                if cond_long[i] and (pos == 0 or cnt < cap):
                    entry_long[i] = True; pos, cnt = 1, cnt + 1
            if sell_sig[i]:
                if pos == 1:
                    exit_long[i] = True; pos, cnt = 0, 0
                if cond_short[i] and (pos == 0 or cnt < cap):
                    entry_short[i] = True; pos, cnt = -1, cnt + 1

        out["entry_long"] = entry_long
        out["entry_short"] = entry_short
        out["exit_long"] = exit_long
        out["exit_short"] = exit_short
        out["stop_price"] = np.nan
        out["cond_long"] = cond_long
        out["cond_short"] = cond_short
        out["bar_exit_long"] = sell_sig
        out["bar_exit_short"] = buy_sig
        out["anchor"] = F["anchor"]
        return out

    # ---- live --------------------------------------------------------------
    def on_candle(self, candle: dict, state: dict) -> Union[Signal, list[Signal], None]:
        if not bool(candle.get("isClosed", False)):
            return None
        p = self.p
        buf = state.setdefault("buf", [])
        t = int(candle["time"])
        buf.append([t, float(candle["open"]), float(candle["high"]), float(candle["low"]),
                    float(candle["close"]), float(candle.get("volume") or 0.0)])
        if len(buf) > LIVE_BUF:
            del buf[0]
        state["n"] = int(state.get("n", 0)) + 1
        n_now = state["n"]

        df = pd.DataFrame(buf, columns=["time", "open", "high", "low", "close", "volume"])
        mt = estimate_mintick(df)
        F = _features(df, p, mt)
        last = len(df) - 1
        b_al, s_al = _align(F, p, mt, np.array([last]))
        b_al, s_al = bool(b_al[0]), bool(s_al[0])

        gap = int(p["sig_gap"])
        lb, ls = state.get("last_buy"), state.get("last_sell")
        buy_sig = b_al and not state.get("prev_buy_al", False) and (lb is None or n_now - lb >= gap)
        sell_sig = s_al and not state.get("prev_sell_al", False) and (ls is None or n_now - ls >= gap)
        state["prev_buy_al"], state["prev_sell_al"] = b_al, s_al
        if buy_sig:
            state["last_buy"] = n_now
        if sell_sig:
            state["last_sell"] = n_now

        px = float(candle["close"])
        sigs: list[Signal] = []
        pos, cnt = int(state.get("pos", 0)), int(state.get("count", 0))
        cap = max(1, int(p["pyramiding"]))
        go_long = bool(p["sides"].get("long", True))
        go_short = bool(p["sides"].get("short", False))
        if buy_sig:
            if pos == -1:
                sigs.append(Signal("short", "exit", px, t, "rcp_buy")); pos, cnt = 0, 0
            if go_long and (pos == 0 or (pos == 1 and cnt < cap)):
                sigs.append(Signal("long", "entry", px, t, "rcp_buy")); pos, cnt = 1, cnt + 1
        if sell_sig:
            if pos == 1:
                sigs.append(Signal("long", "exit", px, t, "rcp_sell")); pos, cnt = 0, 0
            if go_short and (pos == 0 or (pos == -1 and cnt < cap)):
                sigs.append(Signal("short", "entry", px, t, "rcp_sell")); pos, cnt = -1, cnt + 1
        state["pos"], state["count"] = pos, cnt
        if not sigs:
            return None
        return sigs[0] if len(sigs) == 1 else sigs
