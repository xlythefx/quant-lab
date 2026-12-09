"""
VWMA Momentum (Trend) H1 - V2 — vwma_momentum_trend with the three entry
filters removed (Dec 09, 2026).

Why V2 exists: the RSI, trend-EMA and volume filters of V1 were tested one at a
time and together on all 182 Binance coins at 1h (zero cost, data up to Nov 05,
2025) and none beat skipping buys at random:
  - RSI(21) floor 30 never fired once in 2.8 million buy-ready hours (price held
    above a rising 5-day VWMA already means ups beat downs); floor 50 = no change.
  - Trend EMA 200 (≈ 8 days) is barely slower than the 5-day VWMA: +0.02 Sharpe.
  - Volume × 1.2 blocks 70% of buy-ready hours, mostly just delaying the buy: +0.03,
    below the random-skip placebo (+0.10..+0.14).
So V2 keeps only the knobs that matter: the VWMA length, the sustained-break
wait (`confirm_bars`) and the direction. V1 stays as it was, so old runs still load.

`confirm_bars` default is 3 (V1: 1). Values 2..8 form a flat plateau on 182 coins,
and an anchored yearly walk-forward (2019-2025) picked 4/8/8/6/6/6/6, never 1:
out-of-sample Sharpe 1.35 vs 1.23 for always-1 and 1.36 for always-3.

Risk exits were tried and REMOVED (Dec 09, 2026). A close-based profit lock
(back to the buy price after being up 3/5/8/12%) and a trailing stop (5/8/12/20%
under the best close) were both worse at every level on 182 coins: basket Sharpe
1.19 without them vs 1.10-1.17 (lock) and 0.79-1.16 (trail). The trend's normal
5-12% dips trip them and the rest of the run is missed. Don't add them back.

Rules (1h defaults):
  - BUY when the last confirm_bars+1 closes are above the VWMA and the VWMA is rising.
  - EXIT_LONG when a close is below the VWMA and the VWMA is falling.
  - Shorts mirror it but are OFF by default (they lost money on 182 coins).
  - No stop, no sizing tricks: live size is the acceptor's fixed lots.

Engine contract: cond_long/cond_short (raw per-bar entries), bar_exit_long/short
(per-bar exits). The engine owns position state.
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from services.strategies.base import (
    Strategy, StrategyMeta, ParamSpec, ParamType, Signal, OverlaySpec,
)


def _vwma(close: pd.Series, volume: pd.Series, length: int) -> pd.Series:
    pv = (close * volume).rolling(length).sum()
    vsum = volume.rolling(length).sum().replace(0, np.nan)
    return pv / vsum


class VwmaMomentumTrendH1V2Strategy(Strategy):
    PARAM_SCHEMA = [
        ParamSpec("vwma_length", ParamType.INT, 120, min=20, max=400, step=1, group="Trend",
                  description="VWMA lookback. 120 ≈ 5 days on 1h. Bigger = slower, longer trends."),
        ParamSpec("confirm_bars", ParamType.INT, 3, min=0, max=10, step=1, group="Trend",
                  description="Extra closes price must hold beyond the VWMA before entering "
                              "(a sustained break, not a one-bar poke). 0 = enter on the first close."),
        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": False}, group="Direction",
                  description="Which directions may trade: tick Long and/or Short. Long only by default."),
        ParamSpec("risk_pct", ParamType.FLOAT, 3.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Crypto/spot sizing in the backtest: notional = equity × risk_pct ÷ price. "
                              "Live size is set by the webhook receiver, not by this."),
        ParamSpec("contracts", ParamType.INT, 1, min=1, max=100, step=1, group="Risk",
                  description="Futures sizing: contracts (risk_pct inert on futures)."),
        ParamSpec("pyramiding", ParamType.INT, 1, min=1, max=20, step=1, group="Risk",
                  description="Max entries open at once per side. Keep 1: the live runner holds one position."),
    ]

    META = StrategyMeta(
        id="vwma_momentum_trend_h1_v2",
        name="VWMA Momentum (Trend) H1 - V2",
        description=("VWMA Momentum (Trend) without the RSI, trend-EMA and volume filters (they tested as "
                     "noise on 182 coins). Long-only 1h trend-follower: buy a held break above a rising "
                     "VWMA, exit on a close below a falling VWMA."),
        schema=PARAM_SCHEMA,
        guide=(
            "A slow 1h trend-follower: rides multi-day moves above a rising VWMA (a moving average where "
            "high-volume hours count more; 120 bars ≈ 5 days on 1h).\n\n"
            "- Buys (long) when: the last 4 closes are above the VWMA (a held break, not a one-hour poke) "
            "and the VWMA is rising.\n"
            "- Sells short when: off by default (long only).\n"
            "- Closes the trade when: price closes below the VWMA while the VWMA is falling.\n"
            "- Stop loss: none (a trailing stop and a profit lock were tested on 182 coins and both cut "
            "profits, so they were removed).\n\n"
            "Good to know: V2 of VWMA Momentum (Trend). The RSI, trend-EMA and volume filters were removed "
            "after a 182-coin test showed they did no better than skipping buys at random."
        ),
    )

    OVERLAYS = [
        OverlaySpec("vwma", "VWMA", from_column="vwma", color="#fbbf24", line_width=2),
    ]

    # ---- vectorized (backtest) ----------------------------------------
    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.p
        out = df.copy()
        n = len(out)
        close = out["close"].astype(float)
        vol = out["volume"].astype(float) if "volume" in out.columns else pd.Series(1.0, index=out.index)

        vwma = _vwma(close, vol, int(p["vwma_length"]))
        slope = vwma - vwma.shift(1)

        k = int(p["confirm_bars"]) + 1
        held_above = (close > vwma).rolling(k).sum().eq(k)
        held_below = (close < vwma).rolling(k).sum().eq(k)

        sides = p["sides"]
        long_on = bool(sides.get("long"))
        short_on = bool(sides.get("short"))
        false = pd.Series(False, index=out.index)
        long_cond = (held_above & (slope > 0)) if long_on else false
        short_cond = (held_below & (slope < 0)) if short_on else false
        exit_long_cond = (close < vwma) & (slope < 0)
        exit_short_cond = (close > vwma) & (slope > 0)

        # Display-only single-position markers; real P&L comes from the engine.
        lc = long_cond.fillna(False).to_numpy()
        sc = short_cond.fillna(False).to_numpy()
        xl = exit_long_cond.fillna(False).to_numpy()
        xs = exit_short_cond.fillna(False).to_numpy()
        entry_long = np.zeros(n, dtype=bool); entry_short = np.zeros(n, dtype=bool)
        exit_long = np.zeros(n, dtype=bool); exit_short = np.zeros(n, dtype=bool)
        pos = 0
        for t in range(1, n):
            if pos == 1 and xl[t - 1]:
                exit_long[t] = True; pos = 0
            elif pos == -1 and xs[t - 1]:
                exit_short[t] = True; pos = 0
            if pos == 0:
                if lc[t - 1]:
                    entry_long[t] = True; pos = 1
                elif sc[t - 1]:
                    entry_short[t] = True; pos = -1

        out["entry_long"] = entry_long
        out["entry_short"] = entry_short
        out["exit_long"] = exit_long
        out["exit_short"] = exit_short
        out["stop_price"] = np.full(n, np.nan)
        out["cond_long"] = long_cond.fillna(False).astype(bool)
        out["cond_short"] = short_cond.fillna(False).astype(bool)
        out["bar_exit_long"] = exit_long_cond.fillna(False).astype(bool)
        out["bar_exit_short"] = exit_short_cond.fillna(False).astype(bool)
        out["vwma"] = vwma
        return out

    # ---- on_candle (live) ---------------------------------------------
    def warmup_bars(self) -> int:
        return int(self.p["vwma_length"]) * 4

    def on_candle(self, candle: dict, state: dict) -> Optional[Signal]:
        """Live mirror of the entry/exit timing (single position; live size is set
        by the webhook receiver)."""
        if not bool(candle.get("isClosed", False)):
            return None
        p = self.p
        L = int(p["vwma_length"])
        k = int(p["confirm_bars"]) + 1
        buf = state.setdefault("buf", [])
        buf.append({"time": int(candle["time"]), "close": float(candle["close"]),
                    "volume": float(candle.get("volume", 0.0))})
        keep = max(L * 8, L + k + 2)
        if len(buf) > keep:
            del buf[: len(buf) - keep]
        if len(buf) < L + k + 1:
            return None

        d = pd.DataFrame(buf)
        close = d["close"]
        vwma = _vwma(close, d["volume"], L)
        c = float(close.iloc[-1]); vw = float(vwma.iloc[-1]); sl = vw - float(vwma.iloc[-2])
        if not (np.isfinite(c) and np.isfinite(vw) and np.isfinite(sl)):
            return None
        ts = int(d["time"].iloc[-1])
        rc, rv = close.iloc[-k:], vwma.iloc[-k:]
        ok = bool(rv.notna().all())
        held_above = ok and bool((rc > rv).all())
        held_below = ok and bool((rc < rv).all())

        sides = p["sides"]
        pos = state.get("pos", 0)
        if pos == 0:
            if sides.get("long") and held_above and sl > 0:
                state["pos"] = 1
                return Signal(side="long", kind="entry", price=c, time=ts, reason="vwma_trend_up")
            if sides.get("short") and held_below and sl < 0:
                state["pos"] = -1
                return Signal(side="short", kind="entry", price=c, time=ts, reason="vwma_trend_down")
            return None
        # An exit can coincide with the opposite entry on the same close (a flip). The
        # engine closes and reopens on the same bar, so send both, exit first.
        if pos == 1 and c < vw and sl < 0:
            state["pos"] = 0
            out = [Signal(side="long", kind="exit", price=c, time=ts, reason="vwma_cross")]
            if sides.get("short") and held_below:
                state["pos"] = -1
                out.append(Signal(side="short", kind="entry", price=c, time=ts, reason="vwma_trend_down"))
            return out
        if pos == -1 and c > vw and sl > 0:
            state["pos"] = 0
            out = [Signal(side="short", kind="exit", price=c, time=ts, reason="vwma_cross")]
            if sides.get("long") and held_above:
                state["pos"] = 1
                out.append(Signal(side="long", kind="entry", price=c, time=ts, reason="vwma_trend_up"))
            return out
        return None
