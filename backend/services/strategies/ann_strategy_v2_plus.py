"""
ANN Strategy v2+ (Insights) — the ANN Strategy v2 idea, with its hidden rules turned into settings.

Plain-English rule set (anchor = 1D → "yesterday", UTC):

  ref  = average ohlc4 of the last `anchor_periods` COMPLETED periods (1 = yesterday only)
  x    = (this bar's ohlc4 − ref) / ref
  band = band_k × the previous period's range, (high − low) / ohlc4

  |x| ≤ band               → keep the current side (no flip)
  band < |x| < fade_pct    → FOLLOW the move: long above ref, short below
  |x| ≥ fade_pct           → FADE the move (bet on a snap-back): short above ref, long below

What the original network really is: it has no biases, so every layer is an odd function and
sign(net(x)) == sign(x) for |x| < 18.133%, and the opposite past it (checked out to ±300%).
So the Original = this rule with anchor_periods 1, band_k 0, fade_pct 18.133.

The fade part is NOT a training leftover. On BTC/ETH/BNB/RUNE 15m (zero cost, Aug 2017 –
Nov 05, 2025) it adds a lot, and fixed fade levels from ~10% to 18% beat no fade on every
coin, in both 2017–2020 and 2021–2025. The best level differs per coin (the calmer the coin,
the lower: BTC ~8%, ETH/BNB ~10–12%, RUNE ~15–21%), so fade_pct is a per-coin setting:
choose it with walk-forward. Scaling it to recent volatility (10 days – 1 year) was tested
and did worse than a fixed % on every coin, because in wild weeks, when fading pays most,
a volatility-scaled trigger rises and fades less.

  - signal "ann" keeps the network itself for A/B tests (its fade is fixed at 18.133%, so
    fade_pct is ignored).
  - Dead band: the Original flips on every tiny cross of the reference (~3 flips a day on
    15m). The band only lets it flip on a clear move, scaled to the previous period's range
    so the same band_k means the same thing on a calm coin and a wild one. band_k = 0 = off.
  - Sides: a side that is switched off is held flat (e.g. long-only: long or out).

Fill model = QuantLab honest mode: signal on the bar's close, fill at the next bar's open.
None of the defaults are tuned: fade 18 is the network's own level, band_k 0.25 a middle value.
"""
from __future__ import annotations

from typing import Union

import numpy as np
import pandas as pd

from .base import Strategy, StrategyMeta, ParamSpec, ParamType, Signal, OverlaySpec
from .ann_strategy_v2 import (_ANCHORS, ann, period_id, period_start, flip_columns, live_flip)


_SIGNALS = [
    {"value": "trend", "label": "Rule: follow, fade past Fade %"},
    {"value": "ann",   "label": "ANN network (original, fade fixed at 18.13%)"},
]


# ---- reference = average of the last n completed anchor periods --------------------
# Both twins add the n ohlc4 values oldest → newest and then divide, so backtest and live
# get bit-identical references (a rolling mean would differ in the last digits).
def period_ref(df: pd.DataFrame, anchor: str, n: int):
    """Per bar: (mean ohlc4 of the previous n COMPLETED periods, previous period's range as
    (high − low) / ohlc4). NaN until n full periods have completed. The first period only
    counts if the data starts exactly on its boundary. n = 1 equals prev_period_stats()."""
    t = df["time"].to_numpy(dtype="int64")
    pid = period_id(t, anchor)
    g = pd.DataFrame({
        "pid": pid,
        "o": df["open"].astype(float).to_numpy(), "h": df["high"].astype(float).to_numpy(),
        "l": df["low"].astype(float).to_numpy(),  "c": df["close"].astype(float).to_numpy(),
    }).groupby("pid", sort=True).agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"))
    o4 = (g["o"] + g["h"] + g["l"] + g["c"]) / 4.0
    rng = (g["h"] - g["l"]) / o4
    if len(t) and t[0] != period_start(pid[0], anchor):
        o4.iloc[0] = rng.iloc[0] = np.nan
    total = o4.shift(n)
    for j in range(n - 1, 0, -1):
        total = total + o4.shift(j)
    return (total / n).reindex(pid).to_numpy(), rng.shift(1).reindex(pid).to_numpy()


def live_period_ref(candle: dict, state: dict, anchor: str, n: int):
    """on_candle twin of period_ref(): feed one closed candle, get (ref, prev range) for
    this bar, or (None, None) while fewer than n full periods have completed."""
    ts = int(candle["time"])
    o, h, l, c = (float(candle[k]) for k in ("open", "high", "low", "close"))
    pid = int(period_id(ts, anchor))
    cur = state.get("cur")
    if cur is None or cur["pid"] != pid:
        if cur is not None:
            if cur["complete"]:
                o4 = (cur["o"] + cur["h"] + cur["l"] + cur["c"]) / 4.0
                state["hist"] = ((state.get("hist") or []) + [[o4, (cur["h"] - cur["l"]) / o4]])[-n:]
            else:
                state["hist"] = []
        state["cur"] = {"pid": pid, "o": o, "h": h, "l": l, "c": c,
                        "complete": cur is not None or ts == period_start(pid, anchor)}
    else:
        cur["h"], cur["l"], cur["c"] = max(cur["h"], h), min(cur["l"], l), c
    hist = (state.get("hist") or [])[-n:]
    if len(hist) < n:
        return None, None
    total = 0.0
    for v in hist:
        total += v[0]
    return total / n, hist[-1][1]


def _bias(x, rng, band_k: float, signal: str, fade_pct: float):
    """+1 / -1 past the band, NaN inside it (= keep the last side). Works on arrays and floats."""
    x = np.asarray(x, dtype=float)
    if signal == "ann":
        s = np.sign(ann(x))
    else:
        s = np.sign(x)
        if fade_pct > 0:
            s = np.where(np.abs(x) >= fade_pct / 100.0, -s, s)
    outside = np.abs(x) > band_k * np.asarray(rng, dtype=float)
    return np.where(outside & (s > 0), 1.0, np.where(outside & (s < 0), -1.0, np.nan))


class AnnStrategyV2Plus(Strategy):
    PARAM_SCHEMA = [
        ParamSpec("signal", ParamType.SELECT, "trend", group="Signal", options=_SIGNALS,
                  description="Rule = follow the move away from the anchor average, and bet on a "
                              "snap-back once it passes Fade %. ANN = the original network, which "
                              "is the same rule with Fade % fixed at 18.13%."),
        ParamSpec("anchor", ParamType.SELECT, "1D", group="Signal", options=_ANCHORS,
                  description="Price is compared with PAST periods' average price (ohlc4). "
                              "1 day = yesterday, UTC."),
        ParamSpec("anchor_periods", ParamType.INT, 1, min=1, max=10, step=1, group="Signal",
                  description="How many past anchor periods to average. 1 = yesterday only (the "
                              "original); 3 = the average of the last 3 days. Live needs this many "
                              "full periods of history before its first signal."),
        ParamSpec("fade_pct", ParamType.FLOAT, 18.0, min=0.0, max=50.0, step=0.5, group="Signal",
                  description="Snap-back trigger: once price is this % or more away from the anchor "
                              "average, bet on a snap-back instead of following the move. 18 ≈ the "
                              "original network. 0 = always follow. The best level differs per coin "
                              "(calmer coins lower), so tune it per coin with walk-forward. "
                              "Not used by the ANN network signal."),
        ParamSpec("band_k", ParamType.FLOAT, 0.25, min=0.0, max=2.0, step=0.05, group="Signal",
                  description="Dead band as a multiple of the previous period's high−low range. "
                              "0.25 = must be a quarter of yesterday's range past the average to "
                              "flip. 0 = no band (flips like the original)."),
        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": True}, group="Direction",
                  description="A side that is off is held flat instead."),
        ParamSpec("risk_pct", ParamType.FLOAT, 3.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Position size as % of equity."),
    ]

    META = StrategyMeta(
        id="ann_v2_plus",
        name="ANN Strategy v2+ (Insights)",
        description=("ANN Strategy v2 with its hidden rules as settings: follow the move away from "
                     "yesterday's average price, bet on a snap-back once the move passes Fade % "
                     "(tunable per coin; the original fixes it at ~18%), a dead band so it only "
                     "flips on clear moves, and long/short switches."),
        schema=PARAM_SCHEMA,
        guide=(
            "Follows the move away from yesterday's average price, and bets on a snap-back once the "
            "move gets too big. It's ANN Strategy v2 with its hidden rules turned into settings.\n\n"
            "- Buys (long) when: price is above the anchor average (past the dead band), or more "
            "than Fade % below it (it bets on a bounce).\n"
            "- Sells short when: price is below the anchor average, or more than Fade % above it "
            "(it bets against a pump).\n"
            "- Closes the trade when: the signal switches side. It closes and flips the other way on "
            "the same bar. Inside the dead band (a buffer zone around the average) it keeps its "
            "position.\n"
            "- Stop loss: none.\n\n"
            "Good to know: Fade % is where it switches from following to betting on a snap-back. "
            "The original network fixes it at about 18%; the best level differs per coin (calmer "
            "coins lower), so tune it per coin. Fade 0 = always follow. Anchor periods averages the "
            "last few days instead of only yesterday."
        ),
    )

    OVERLAYS = [
        OverlaySpec("anchor",  "Anchor average",   from_column="anchor",  color="#60a5fa",
                    line_width=2, line_style="dashed"),
        OverlaySpec("band_up", "Long above",        from_column="band_up", color="#22c55e"),
        OverlaySpec("band_dn", "Short below",       from_column="band_dn", color="#ef4444"),
    ]

    def warmup_bars(self) -> int:
        # The live daemon fetches at most 1000 bars; past that, the runner warms up on its own.
        return 1000 if (self.p["anchor"] == "1W" or int(self.p["anchor_periods"]) > 1) else 500

    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.p
        out = df.copy()
        ref, prev_rng = period_ref(out, p["anchor"], int(p["anchor_periods"]))
        o4 = ((out["open"] + out["high"] + out["low"] + out["close"]) / 4.0).to_numpy(dtype=float)
        k = float(p["band_k"])
        out["anchor"]  = ref
        out["band_up"] = ref * (1.0 + k * prev_rng)
        out["band_dn"] = ref * (1.0 - k * prev_rng)
        bias = _bias((o4 - ref) / ref, prev_rng, k, str(p["signal"]), float(p["fade_pct"]))
        return flip_columns(out, bias, p["sides"])

    def on_candle(self, candle: dict, state: dict) -> Union[Signal, list[Signal], None]:
        if not bool(candle.get("isClosed", False)):
            return None
        p = self.p
        ref, prev_rng = live_period_ref(candle, state, p["anchor"], int(p["anchor_periods"]))
        bias = None
        if ref is not None:
            o4 = (float(candle["open"]) + float(candle["high"]) + float(candle["low"]) + float(candle["close"])) / 4.0
            b = float(_bias(np.array([(o4 - ref) / ref]), np.array([prev_rng]),
                            float(p["band_k"]), str(p["signal"]), float(p["fade_pct"]))[0])
            bias = None if np.isnan(b) else int(b)
        return live_flip(state, bias, p["sides"], int(candle["time"]), float(candle["close"]), "ann_flip")
