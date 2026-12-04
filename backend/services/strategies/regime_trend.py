"""
Regime Trend — the Regime Studio's "Trade it": turns a trend detector's colors
straight into trades.

  Up        -> be long
  Down      -> be short
  Sideways  -> be out of the market ("go flat" — the user's choice, Dec 04, 2026)

A side that is switched off is held flat instead. One position at a time; a
color change from Up straight to Down closes the long and opens the short on
the same candle (EXIT_LONG then SELL).

The colors come from services/strategies/trend_regimes.py — the exact code that
colors the Studio chart — so what you tuned there is what trades here.

Live: on_candle keeps a rolling buffer of candles and re-runs the detector on it
each closed candle. The buffer is long enough for the slow indicators (moving
averages, ADX smoothing) to match the full-history backtest; the live check
(services/live_check.py) proves it per setting.
"""
from __future__ import annotations

from typing import Union

import numpy as np
import pandas as pd

from services.strategies import trend_regimes as tr
from services.strategies.base import ParamSpec, ParamType, Signal, Strategy, StrategyMeta

_METHOD_OPTIONS = [{"value": k, "label": m["label"]} for k, m in tr.METHODS.items()]


def _knob_specs() -> list[ParamSpec]:
    """One ParamSpec per detector slider, grouped by method (keys are unique across methods)."""
    out = []
    for m in tr.METHODS.values():
        for k in m["knobs"]:
            is_int = isinstance(k["default"], int)
            out.append(ParamSpec(k["key"], ParamType.INT if is_int else ParamType.FLOAT, k["default"],
                                 min=k["min"], max=k["max"], step=k["step"], group=m["label"],
                                 description=k["help"]))
    return out


class RegimeTrendStrategy(Strategy):
    PARAM_SCHEMA = [
        ParamSpec("method", ParamType.SELECT, tr.DEFAULT_METHOD, group="Detector", options=_METHOD_OPTIONS,
                  description="Which trend detector colors the candles. Only that method's sliders matter."),
        *_knob_specs(),
        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": True}, group="Direction",
                  description="A side that is off is held flat instead (e.g. longs only = out of the "
                              "market while the color is Down)."),
        ParamSpec("risk_pct", ParamType.FLOAT, 3.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Position size as % of equity."),
    ]

    META = StrategyMeta(
        id="regime_trend",
        name="Regime Trend (Studio)",
        description=("Trades the Regime Studio's trend colors: long while Up, short while Down, "
                     "flat while Sideways. Pick the detector and its settings in Market Lab → "
                     "Regime Studio."),
        schema=PARAM_SCHEMA,
        guide=(
            "Follows whatever trend detector you tuned in the Regime Studio: in the market while it "
            "sees a trend, out while it sees sideways.\n\n"
            "- Buys (long) when: the color turns Up.\n"
            "- Sells short when: the color turns Down.\n"
            "- Closes the trade when: the color changes. Up to Down closes the long and opens the "
            "short on the same candle. Sideways closes and waits.\n\n"
            "It is a research tool: its job is to show whether the colors can be traded at all."
        ),
    )

    # ---- shared pieces ------------------------------------------------------
    def _labels(self, df: pd.DataFrame) -> tuple[np.ndarray, int]:
        labels, warm, _ = tr.detect(df, self.p["method"], self.p)
        return labels, warm

    def _target(self, label: int) -> int:
        sides = self.p["sides"]
        if label == tr.UP and sides.get("long"):
            return 1
        if label == tr.DOWN and sides.get("short"):
            return -1
        return 0

    def warmup_bars(self) -> int:
        return tr.warmup_bars(self.p["method"], tr.method_params(self.p["method"], self.p))

    def _buffer_len(self) -> int:
        # Long enough that the moving average / ADX smoothing has forgotten where
        # the buffer starts (≈ the full-history backtest value).
        p = tr.method_params(self.p["method"], self.p)
        slow = max(p.get("ma_length", 0) * 8, p.get("adx_period", 0) * 40,
                   p.get("entry_lookback", 0) * 4, self.warmup_bars() * 2)
        return int(max(1000, slow))

    # ---- backtest -----------------------------------------------------------
    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        labels, warm = self._labels(out)
        n = len(out)
        sides = self.p["sides"]
        target = np.zeros(n, dtype=np.int8)
        if sides.get("long"):
            target[labels == tr.UP] = 1
        if sides.get("short"):
            target[labels == tr.DOWN] = -1
        target[: min(warm, n)] = 0                     # no trades while the indicators settle
        prev = np.concatenate(([0], target[:-1])) if n else target
        out["entry_long"] = (target == 1) & (prev != 1)
        out["exit_long"] = (prev == 1) & (target != 1)
        out["entry_short"] = (target == -1) & (prev != -1)
        out["exit_short"] = (prev == -1) & (target != -1)
        out["stop_price"] = np.nan
        return out

    # ---- live ---------------------------------------------------------------
    def on_candle(self, candle: dict, state: dict) -> Union[Signal, list[Signal], None]:
        """Exits first, then an entry (so Up -> Down flips on one candle).
        State: buf (recent candles), pos (0 / 1 / -1)."""
        if not bool(candle.get("isClosed", False)):
            return None
        buf = state.setdefault("buf", [])
        buf.append({
            "time": int(candle["time"]), "open": float(candle["open"]), "high": float(candle["high"]),
            "low": float(candle["low"]), "close": float(candle["close"]),
            "volume": float(candle.get("volume", 0.0)),
        })
        keep = self._buffer_len()
        if len(buf) > keep:
            del buf[: len(buf) - keep]
        labels, warm = self._labels(pd.DataFrame(buf))
        target = self._target(int(labels[-1])) if len(buf) > warm else 0

        pos = int(state.get("pos", 0))
        c, ts = float(candle["close"]), int(candle["time"])
        sigs: list[Signal] = []
        if pos == 1 and target != 1:
            sigs.append(Signal(side="long", kind="exit", price=c, time=ts, reason="color_change"))
            pos = 0
        elif pos == -1 and target != -1:
            sigs.append(Signal(side="short", kind="exit", price=c, time=ts, reason="color_change"))
            pos = 0
        if pos == 0 and target == 1:
            sigs.append(Signal(side="long", kind="entry", price=c, time=ts, reason="trend_up"))
            pos = 1
        elif pos == 0 and target == -1:
            sigs.append(Signal(side="short", kind="entry", price=c, time=ts, reason="trend_down"))
            pos = -1
        state["pos"] = pos
        if not sigs:
            return None
        return sigs[0] if len(sigs) == 1 else sigs
