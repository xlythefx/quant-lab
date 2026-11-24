"""
ANN Strategy v3 — the ANN rule with only the settings that earned their place.

Plain-English rule set (anchor = 1D → "yesterday", UTC):

  x = (this bar's ohlc4 − previous period's ohlc4) / previous period's ohlc4

  |x| <  fade_pct  → FOLLOW the move: long above yesterday's average, short below
  |x| >= fade_pct  → FADE it (bet on a snap-back): short above, long below
  A flip only happens on a bar whose volume is at least vol_mult × the average volume of
  the previous 96 bars (1 day on 15m). On a quieter bar it keeps its current side.

  vol_mult 0 + fade_pct 18.133 = the Original (ann_v2_original) exactly.

Why these two settings and nothing else (screen Nov 10, 2026: BTC/ETH/BNB/RUNE 15m, zero
cost, Aug 2017 – Nov 05, 2025, the holdout from Nov 06, 2025 untouched):
  - fade_pct: fixed fade levels from ~10% to 18% beat no fade on every coin, in both
    2017–2020 and 2021–2025. The best level differs per coin (calmer coins lower), so tune
    it per coin with walk-forward. A volatility-scaled trigger did worse on every coin.
  - vol_mult: "only flip on normal-or-heavy volume" helped BTC and ETH a lot in both halves
    and was about neutral on BNB/RUNE at 1×. At 1.5–2× it hurt RUNE. Promising, not
    proven: walk-forward decides.
  - Tested and left out: previous-day VWAP as the anchor, rolling VWMA anchors (24h good,
    12h/48h bad = a spike), holding the snap-back bet until price is back at the average,
    and crash-only / pump-only snap-backs. The dead band and multi-day anchor stay in v2+.

Fill model = QuantLab honest mode: signal on the bar's close, fill at the next bar's open.
"""
from __future__ import annotations

from typing import Union

import numpy as np
import pandas as pd

from .base import Strategy, StrategyMeta, ParamSpec, ParamType, Signal, OverlaySpec
from .ann_strategy_v2 import (_ANCHORS, prev_period_stats, live_prev_period, flip_columns, live_flip)

VOL_BARS = 96   # "normal volume" = the average of the previous 96 bars (1 day on 15m)


def _bias(x, vol, vol_avg, fade_pct: float, vol_mult: float):
    """+1 / -1 when the bar may set the side, NaN = keep the last side. Arrays or floats."""
    x = np.asarray(x, dtype=float)
    s = np.sign(x)
    if fade_pct > 0:
        s = np.where(np.abs(x) >= fade_pct / 100.0, -s, s)
    if vol_mult > 0:
        avg = np.asarray(vol_avg, dtype=float)
        ok = ~np.isnan(avg) & (np.asarray(vol, dtype=float) >= vol_mult * avg)
        s = np.where(ok, s, np.nan)
    return np.where(s > 0, 1.0, np.where(s < 0, -1.0, np.nan))


def prev_volume_avg(vol: np.ndarray) -> np.ndarray:
    """Per bar: mean volume of the previous VOL_BARS bars (NaN until there are that many)."""
    vol = np.asarray(vol, dtype=float)
    out = np.full(len(vol), np.nan)
    if len(vol) > VOL_BARS:
        sums = np.lib.stride_tricks.sliding_window_view(vol, VOL_BARS).sum(axis=1)
        out[VOL_BARS:] = sums[:len(vol) - VOL_BARS] / VOL_BARS
    return out


class AnnStrategyV3(Strategy):
    PARAM_SCHEMA = [
        ParamSpec("anchor", ParamType.SELECT, "1D", group="Signal", options=_ANCHORS,
                  description="Price is compared with the PREVIOUS period's average (ohlc4). "
                              "1 day = yesterday, UTC."),
        ParamSpec("fade_pct", ParamType.FLOAT, 18.0, min=0.0, max=50.0, step=0.5, group="Signal",
                  description="Snap-back trigger: once price is this % or more away from the anchor "
                              "average, bet on a snap-back instead of following the move. 18 ≈ the "
                              "original network. 0 = always follow. The best level differs per coin "
                              "(calmer coins lower), so tune it per coin with walk-forward."),
        ParamSpec("vol_mult", ParamType.FLOAT, 1.0, min=0.0, max=3.0, step=0.25, group="Signal",
                  description="Volume check: only flip on a bar whose volume is at least this many "
                              "times the average of the previous 96 bars (1 day on 15m). Quieter "
                              "bars keep the current side. 0 = off (flips on any bar, like the "
                              "Original)."),
        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": True}, group="Direction",
                  description="A side that is off is held flat instead."),
        ParamSpec("risk_pct", ParamType.FLOAT, 3.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Position size as % of equity."),
    ]

    META = StrategyMeta(
        id="ann_v3",
        name="ANN Strategy v3",
        description=("The ANN rule with only what earned its place: follow the move away from "
                     "yesterday's average price, bet on a snap-back past Fade % (tunable per coin), "
                     "and only flip on bars with normal-or-heavy volume."),
        schema=PARAM_SCHEMA,
        guide=(
            "Follows the move away from yesterday's average price, bets on a snap-back once the move "
            "gets too big, and only changes its mind on a bar with real volume behind it.\n\n"
            "- Buys (long) when: price is above yesterday's average, or more than Fade % below it "
            "(it bets on a bounce), on a bar with at least normal volume.\n"
            "- Sells short when: price is below yesterday's average, or more than Fade % above it "
            "(it bets against a pump), on a bar with at least normal volume.\n"
            "- Closes the trade when: the signal switches side on a bar with enough volume. It closes "
            "and flips the other way on the same bar.\n"
            "- Stop loss: none.\n\n"
            "Good to know: always in the market unless you switch a side off. 'Normal volume' is the "
            "average of the previous 96 bars (one day on 15m). Volume check 0 and Fade % 18 make it "
            "behave like the Original."
        ),
    )

    OVERLAYS = [
        OverlaySpec("anchor", "Prev period ohlc4", from_column="anchor", color="#60a5fa",
                    line_width=2, line_style="dashed"),
    ]

    def warmup_bars(self) -> int:
        return 1000 if self.p["anchor"] == "1W" else 500

    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.p
        out = df.copy()
        prev_o4, _ = prev_period_stats(out, p["anchor"])
        o4 = ((out["open"] + out["high"] + out["low"] + out["close"]) / 4.0).to_numpy(dtype=float)
        vol = out["volume"].to_numpy(dtype=float)
        out["anchor"] = prev_o4
        bias = _bias((o4 - prev_o4) / prev_o4, vol, prev_volume_avg(vol),
                     float(p["fade_pct"]), float(p["vol_mult"]))
        return flip_columns(out, bias, p["sides"])

    def on_candle(self, candle: dict, state: dict) -> Union[Signal, list[Signal], None]:
        if not bool(candle.get("isClosed", False)):
            return None
        p = self.p
        prev_o4, _ = live_prev_period(candle, state, p["anchor"])
        vols = state.setdefault("vols", [])
        vol = float(candle.get("volume") or 0.0)
        vol_avg = (np.array(vols, dtype=float).sum() / VOL_BARS) if len(vols) == VOL_BARS else np.nan
        vols.append(vol)
        if len(vols) > VOL_BARS:
            del vols[0]
        bias = None
        if prev_o4 is not None:
            o4 = (float(candle["open"]) + float(candle["high"]) + float(candle["low"]) + float(candle["close"])) / 4.0
            b = float(_bias(np.array([(o4 - prev_o4) / prev_o4]), np.array([vol]), np.array([vol_avg]),
                            float(p["fade_pct"]), float(p["vol_mult"]))[0])
            bias = None if np.isnan(b) else int(b)
        return live_flip(state, bias, p["sides"], int(candle["time"]), float(candle["close"]), "ann_flip")
