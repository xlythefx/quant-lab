# Reference template (start every new strategy from this)

A complete, valid strategy that passes the live check: a moving-average cross with an optional
close-based stop-loss. Keep its shape:

- `_indicators(df)`: causal indicator columns, used by both the backtest and live;
- `_decide(...)`: ALL entry and exit rules for one closed candle, used by both;
- `vectorized(df)`: the backtest loop, which calls `_decide` once per candle;
- `on_candle(candle, state)`: live, which calls `_decide` on the newest candle;
- `warmup_bars()` and `reset_position(state)`.

Change the id, class name, settings, indicators and rules; keep the plumbing.

```python
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from services.strategies.base import (
    OverlaySpec, ParamSpec, ParamType, Signal, Strategy, StrategyMeta,
)


class MaCrossTemplateStrategy(Strategy):
    PARAM_SCHEMA = [
        ParamSpec("fast", ParamType.INT, 20, min=2, max=200, step=1, group="Moving averages",
                  description="Candles in the fast average."),
        ParamSpec("slow", ParamType.INT, 50, min=5, max=500, step=1, group="Moving averages",
                  description="Candles in the slow average."),
        ParamSpec("stop_loss_pct", ParamType.FLOAT, 0.0, min=0.0, max=50.0, step=0.1, group="Risk",
                  description="Exit when a close is this % against the entry price (0 = off)."),
        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": True}, group="Direction",
                  description="Which directions may trade."),
        ParamSpec("risk_pct", ParamType.FLOAT, 3.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Crypto sizing: % of equity per trade."),
        ParamSpec("contracts", ParamType.INT, 1, min=1, max=100, step=1, group="Risk",
                  description="Futures sizing: contracts per trade."),
    ]
    META = StrategyMeta(
        id="ma_cross_template",
        name="MA Cross (template)",
        description="Long when the fast average crosses above the slow one, short when it crosses "
                    "below. Optional close-based stop-loss.",
        schema=PARAM_SCHEMA,
        guide=(
            "Follows the trend using two moving averages (the average closing price over the last "
            "N candles).\n\n"
            "- Buys (long) when: the fast average crosses above the slow one.\n"
            "- Sells short when: the fast average crosses below the slow one.\n"
            "- Closes the trade when: the averages cross back, or a close is past the stop-loss %."
        ),
    )
    OVERLAYS = [
        OverlaySpec("fast_ma", "Fast MA", from_column="fast_ma", color="#fbbf24", line_width=2),
        OverlaySpec("slow_ma", "Slow MA", from_column="slow_ma", color="#22d3ee", line_width=2),
    ]

    # ---- shared by the backtest AND live ------------------------------------
    def _indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        """Causal indicator columns: the value at row i uses rows 0..i only."""
        p = self.p
        close = df["close"].astype(float)
        fast = close.rolling(int(p["fast"])).mean()
        slow = close.rolling(int(p["slow"])).mean()
        above = fast > slow
        prev_above = above.shift(1, fill_value=False)
        ready = (fast.notna() & slow.notna()
                 & fast.shift(1).notna() & slow.shift(1).notna())
        return pd.DataFrame({
            "fast_ma": fast,
            "slow_ma": slow,
            "cross_up": ready & above & ~prev_above,
            "cross_down": ready & ~above & prev_above,
        }, index=df.index)

    def _decide(self, pos: int, entry_price: Optional[float], close: float,
                row) -> tuple[int, Optional[float], list]:
        """ALL trading rules for one closed candle.

        Returns (new_pos, new_entry_price, actions). actions is a list of
        (side, kind) pairs, in the order they must be sent."""
        p = self.p
        allow_long = bool(p["sides"].get("long", True))
        allow_short = bool(p["sides"].get("short", True))
        stop = float(p["stop_loss_pct"]) / 100.0
        cross_up, cross_down = bool(row["cross_up"]), bool(row["cross_down"])
        actions = []

        # 1) exits first
        if pos == 1 and (cross_down or (stop > 0 and close <= entry_price * (1 - stop))):
            actions.append(("long", "exit"))
            pos, entry_price = 0, None
        elif pos == -1 and (cross_up or (stop > 0 and close >= entry_price * (1 + stop))):
            actions.append(("short", "exit"))
            pos, entry_price = 0, None

        # 2) then entries (an exit above + an entry here = a flip on one candle)
        if pos == 0:
            if cross_up and allow_long:
                actions.append(("long", "entry"))
                pos, entry_price = 1, close
            elif cross_down and allow_short:
                actions.append(("short", "entry"))
                pos, entry_price = -1, close
        return pos, entry_price, actions

    # ---- backtest -------------------------------------------------------------
    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        ind = self._indicators(out)
        n = len(out)
        cols = {k: np.zeros(n, dtype=bool)
                for k in ("entry_long", "entry_short", "exit_long", "exit_short")}
        close = out["close"].to_numpy(dtype=float)
        rows = ind[["cross_up", "cross_down"]].to_dict("records")
        pos, entry_price = 0, None
        for i in range(n):
            pos, entry_price, actions = self._decide(pos, entry_price, float(close[i]), rows[i])
            for side, kind in actions:
                cols[f"{kind}_{side}"][i] = True
        for name, values in cols.items():
            out[name] = values
        out["stop_price"] = np.nan
        out["fast_ma"] = ind["fast_ma"]
        out["slow_ma"] = ind["slow_ma"]
        return out

    # ---- live -------------------------------------------------------------------
    def warmup_bars(self) -> int:
        return max(500, 10 * max(int(self.p["fast"]), int(self.p["slow"])))

    def reset_position(self, state: dict) -> None:
        state["pos"] = 0
        state["entry_price"] = None

    def on_candle(self, candle: dict, state: dict):
        if not candle.get("isClosed"):
            return None
        buf = state.setdefault("candles", [])
        buf.append({
            "time": int(candle["time"]),
            "open": float(candle["open"]),
            "high": float(candle["high"]),
            "low": float(candle["low"]),
            "close": float(candle["close"]),
            "volume": float(candle.get("volume") or 0.0),
        })
        keep = self.warmup_bars()
        if len(buf) > keep:
            del buf[: len(buf) - keep]

        row = self._indicators(pd.DataFrame(buf)).iloc[-1]
        close = buf[-1]["close"]
        pos, entry_price, actions = self._decide(
            int(state.get("pos", 0)), state.get("entry_price"), close, row)
        state["pos"], state["entry_price"] = pos, entry_price
        if not actions:
            return None
        return [Signal(side=side, kind=kind, price=close, time=buf[-1]["time"], reason="ma_cross")
                for side, kind in actions]
```
