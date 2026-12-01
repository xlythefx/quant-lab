"""
VWMA Momentum — trend-following with optional volume / RSI / session gates.

Long when close > VWMA AND slope > 0 AND filters pass.
Short when close < VWMA AND slope < 0 AND filters pass.
Exits when momentum stalls (close crosses VWMA against the direction with
slope flipping). Optional flip-into-opposite if the other-side condition
also fires on the exit bar.

Self-contained: VWMA, RSI, session math all inline.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Union

import numpy as np
import pandas as pd

from services.strategies.base import (
    Strategy, StrategyMeta, ParamSpec, ParamType, Signal, OverlaySpec,
)
from services.strategies.session_utils import parse_hhmm, in_window_live, session_mask


# ---------------------------------------------------------------------------
# Indicators (self-contained)
# ---------------------------------------------------------------------------

def _vwma(close: pd.Series, volume: pd.Series, length: int) -> pd.Series:
    pv = (close * volume).rolling(length).sum()
    vsum = volume.rolling(length).sum().replace(0, np.nan)
    return pv / vsum


def _rsi(close: pd.Series, length: int) -> pd.Series:
    diff = close.diff()
    up = diff.clip(lower=0)
    down = -diff.clip(upper=0)
    avg_up = up.ewm(alpha=1 / length, adjust=False).mean()
    avg_down = down.ewm(alpha=1 / length, adjust=False).mean()
    rs = avg_up / avg_down.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


# ---------------------------------------------------------------------------
# Strategy
# ---------------------------------------------------------------------------

class VwmaMomentumStrategy(Strategy):
    PARAM_SCHEMA = [
        ParamSpec("vwma_length",        ParamType.INT,   75,   min=10, max=300, step=1, group="VWMA",
                  description="Bars in the VWMA (volume-weighted moving average) trend line. Bigger = "
                              "slower line that follows longer trends."),
        ParamSpec("use_rsi_filter",     ParamType.BOOL,  True,                          group="RSI",
                  description="On: entries also need RSI to agree (long above the floor, short below the "
                              "ceiling). Off: RSI is ignored."),
        ParamSpec("rsi_length",         ParamType.INT,   14,   min=5,  max=50,  step=1, group="RSI",
                  description="Bars used to calculate RSI (a 0–100 gauge of recent up moves vs down moves)."),
        ParamSpec("rsi_long_min",       ParamType.INT,   40,   min=10, max=80,  step=1, group="RSI",
                  description="Long requires RSI above this floor."),
        ParamSpec("rsi_short_max",      ParamType.INT,   60,   min=20, max=90,  step=1, group="RSI",
                  description="Short requires RSI below this ceiling."),
        ParamSpec("use_volume_filter",  ParamType.BOOL,  True,                          group="Volume",
                  description="On: entries need the bar's volume above its average × the volume "
                              "multiplier. Off: volume is ignored."),
        ParamSpec("vol_length",         ParamType.INT,   45,   min=5,  max=200, step=1, group="Volume",
                  description="Bars in the average volume that each bar's volume is compared against."),
        ParamSpec("vol_mult",           ParamType.FLOAT, 1.05, min=0.5, max=5.0, step=0.05, group="Volume",
                  description="Bar volume must exceed avg × this multiplier."),
        ParamSpec("trade_24_7", ParamType.BOOL, False, group="Sessions",
                  description="Trade any time of day; the session windows below are ignored."),
        ParamSpec("sessions", ParamType.SESSIONS,
                  {
                    "tokyo":  {"enabled": True,  "start": "00:00", "end": "04:00"},
                    "london": {"enabled": True,  "start": "05:00", "end": "09:00"},
                    "ny_am":  {"enabled": True,  "start": "12:30", "end": "16:00"},
                    "ny_pm":  {"enabled": False, "start": "17:00", "end": "20:00"},
                  },
                  group="Sessions",
                  description="UTC session windows where new entries are allowed."),
        ParamSpec("sides", ParamType.SIDES,
                  {"long": True, "short": True},
                  group="Direction",
                  description="Which directions may trade: tick Long and/or Short."),
        ParamSpec("pyramiding", ParamType.INT, 1, min=1, max=20, step=1, group="Risk",
                  description="Max concurrent positions per side. Each tranche is sized at the strategy's Risk%. Set to 1 to disable stacking."),
        ParamSpec("risk_pct", ParamType.FLOAT, 3.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Position size as % of current equity per trade. Notional = equity × risk_pct ÷ entry_price."),
    ]

    META = StrategyMeta(
        id="vwma_momentum",
        name="VWMA Momentum",
        description=("Trend-follow VWMA with optional volume confirmation and RSI gate. "
                     "Exits when momentum stalls (close crosses VWMA with opposite slope)."),
        schema=PARAM_SCHEMA,
        guide=(
            "Follows the trend: buys above a rising VWMA (a 75-bar moving average where high-volume bars "
            "count more), shorts below a falling one.\n\n"
            "- Buys (long) when: price closes above a rising VWMA, the 14-bar RSI (a 0–100 "
            "buying-vs-selling gauge) is above 40, and volume beats its 45-bar average × 1.05.\n"
            "- Sells short when: price closes below a falling VWMA, RSI under 60, same volume check.\n"
            "- Closes the trade when: price closes back across the VWMA and the VWMA has turned against the "
            "trade. If the opposite entry is valid on that bar, it flips straight into it (live too).\n"
            "- Stop loss: none.\n\n"
            "Good to know: new trades open only in the UTC windows 00:00–04:00, 05:00–09:00 and "
            "12:30–16:00 unless Trade 24/7 is on; exits fire any time. RSI and volume checks can be "
            "switched off."
        ),
    )

    OVERLAYS = [
        OverlaySpec("vwma", "VWMA", from_column="vwma", color="#fbbf24", line_width=2),
    ]

    # ---- vectorized (backtest) ----------------------------------------
    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        p = self.p
        out = df.copy()
        close = out["close"].astype(float)
        vol = out["volume"].astype(float) if "volume" in out.columns else pd.Series(1.0, index=out.index)

        vwma = _vwma(close, vol, int(p["vwma_length"]))
        slope = vwma - vwma.shift(1)
        rsi = _rsi(close, int(p["rsi_length"]))
        vol_avg = vol.rolling(int(p["vol_length"])).mean()

        ts_for_mask = pd.to_datetime(out["time"], unit="s", utc=True)
        ts_for_mask.index = out.index
        if bool(p.get("trade_24_7")):
            in_session = pd.Series(True, index=out.index)
        else:
            in_session = session_mask(ts_for_mask, p["sessions"])

        if bool(p["use_rsi_filter"]):
            rsi_long_ok  = rsi > float(p["rsi_long_min"])
            rsi_short_ok = rsi < float(p["rsi_short_max"])
        else:
            rsi_long_ok  = pd.Series(True, index=out.index)
            rsi_short_ok = pd.Series(True, index=out.index)

        if bool(p["use_volume_filter"]):
            vol_ok = vol > vol_avg * float(p["vol_mult"])
        else:
            vol_ok = pd.Series(True, index=out.index)

        trend_up   = (close > vwma) & (slope > 0)
        trend_down = (close < vwma) & (slope < 0)

        sides = p["sides"]
        long_cond  = (in_session & trend_up   & rsi_long_ok  & vol_ok) if sides.get("long")  else pd.Series(False, index=out.index)
        short_cond = (in_session & trend_down & rsi_short_ok & vol_ok) if sides.get("short") else pd.Series(False, index=out.index)

        # Walk-forward: exits when momentum flips against position.
        n = len(out)
        entry_long  = np.zeros(n, dtype=bool)
        entry_short = np.zeros(n, dtype=bool)
        exit_long   = np.zeros(n, dtype=bool)
        exit_short  = np.zeros(n, dtype=bool)
        stop_price  = np.full(n, np.nan)

        close_a = close.to_numpy()
        vwma_a  = vwma.to_numpy()
        slope_a = slope.to_numpy()
        lc      = long_cond.to_numpy()
        sc      = short_cond.to_numpy()

        pos = 0
        for t in range(n):
            c = close_a[t]; vw = vwma_a[t]; sl = slope_a[t]
            if not (np.isfinite(c) and np.isfinite(vw) and np.isfinite(sl)):
                continue
            if pos == 0:
                if lc[t]:
                    pos = 1
                    entry_long[t] = True
                elif sc[t]:
                    pos = -1
                    entry_short[t] = True
            elif pos == 1:
                # exit long when close < vwma and slope < 0
                if c < vw and sl < 0:
                    exit_long[t] = True
                    pos = 0
                    # opportunity to flip on same bar
                    if sc[t]:
                        pos = -1
                        entry_short[t] = True
            else:  # pos == -1
                if c > vw and sl > 0:
                    exit_short[t] = True
                    pos = 0
                    if lc[t]:
                        pos = 1
                        entry_long[t] = True

        out["entry_long"]  = entry_long
        out["entry_short"] = entry_short
        out["exit_long"]   = exit_long
        out["exit_short"]  = exit_short
        out["stop_price"]  = stop_price
        out["vwma"]        = vwma

        # Raw per-bar conditions used by the pyramiding-capable backtest
        # engine. The state-machine columns above stay for one-shot consumers
        # and any callers still relying on edge-triggered semantics.
        # bar_exit_* mirror the in-loop FSM exit checks but are stateless,
        # which is what the tranche-based engine needs.
        exit_long_cond  = (close < vwma) & (slope < 0)
        exit_short_cond = (close > vwma) & (slope > 0)
        out["cond_long"]      = long_cond.fillna(False).astype(bool)
        out["cond_short"]     = short_cond.fillna(False).astype(bool)
        out["bar_exit_long"]  = exit_long_cond.fillna(False).astype(bool)
        out["bar_exit_short"] = exit_short_cond.fillna(False).astype(bool)
        return out

    def warmup_bars(self) -> int:
        p = self.p
        return max(int(p["vwma_length"]), int(p["rsi_length"]), int(p["vol_length"])) * 4

    def reset_position(self, state: dict) -> None:
        state["pos"] = 0
        state["count"] = 0

    # ---- on_candle (live) ---------------------------------------------
    def on_candle(self, candle: dict, state: dict) -> Union[Signal, list[Signal], None]:
        """Mirrors the backtest engine bar for bar: exits first (any time of day), then a
        new entry or one more stacked tranche (up to `pyramiding`) when the entry
        condition holds. An exit bar whose opposite entry is valid flips on that bar.
        State: buf, pos (0/1/-1), count (open tranches)."""
        if not bool(candle.get("isClosed", False)):
            return None
        p = self.p
        warmup = self.warmup_bars()
        buf = state.setdefault("buf", [])
        buf.append({
            "time": int(candle["time"]),
            "open": float(candle["open"]),
            "high": float(candle["high"]),
            "low":  float(candle["low"]),
            "close": float(candle["close"]),
            "volume": float(candle.get("volume", 0.0)),
        })
        if len(buf) > warmup * 2:
            del buf[: len(buf) - warmup * 2]
        if len(buf) < warmup:
            return None

        df = pd.DataFrame(buf)
        close = df["close"]; high = df["high"]; low = df["low"]; vol = df["volume"]
        vwma = _vwma(close, vol, int(p["vwma_length"]))
        slope = vwma - vwma.shift(1)
        rsi = _rsi(close, int(p["rsi_length"]))
        vol_avg = vol.rolling(int(p["vol_length"])).mean()

        c = float(close.iloc[-1]); vw = float(vwma.iloc[-1]); sl = float(slope.iloc[-1])
        if not (np.isfinite(c) and np.isfinite(vw) and np.isfinite(sl)):
            return None
        ts = int(df["time"].iloc[-1])

        if bool(p.get("trade_24_7")):
            in_sess = True
        else:
            utc = datetime.fromtimestamp(ts, tz=timezone.utc).time()
            in_sess = False
            for cfg in (p["sessions"] or {}).values():
                if not cfg or not cfg.get("enabled"):
                    continue
                if in_window_live(utc, (parse_hhmm(cfg.get("start", "00:00")), parse_hhmm(cfg.get("end", "00:00")))):
                    in_sess = True
                    break

        rsi_v = float(rsi.iloc[-1])
        v = float(vol.iloc[-1]); va = float(vol_avg.iloc[-1])   # NaN avg → volume check fails, like the backtest

        rsi_long_ok  = (not bool(p["use_rsi_filter"])) or (rsi_v > float(p["rsi_long_min"]))
        rsi_short_ok = (not bool(p["use_rsi_filter"])) or (rsi_v < float(p["rsi_short_max"]))
        vol_ok = (not bool(p["use_volume_filter"])) or (v > va * float(p["vol_mult"]))

        sides = p["sides"]
        long_ok  = bool(in_sess and sides.get("long")  and c > vw and sl > 0 and rsi_long_ok  and vol_ok)
        short_ok = bool(in_sess and sides.get("short") and c < vw and sl < 0 and rsi_short_ok and vol_ok)
        cap = max(1, int(p.get("pyramiding", 1)))
        pos = int(state.get("pos", 0))
        count = int(state.get("count", 1 if pos != 0 else 0))   # older saved states have no count

        sigs: list[Signal] = []
        # Exits first, not session-gated (the engine closes every tranche at once).
        if pos == 1 and c < vw and sl < 0:
            sigs.append(Signal(side="long", kind="exit", price=c, time=ts, reason="vwma_flip"))
            pos, count = 0, 0
        elif pos == -1 and c > vw and sl > 0:
            sigs.append(Signal(side="short", kind="exit", price=c, time=ts, reason="vwma_flip"))
            pos, count = 0, 0
        # Then a new entry, or one more tranche on the side already held.
        if long_ok and (pos == 0 or (pos == 1 and count < cap)):
            sigs.append(Signal(side="long", kind="entry", price=c, time=ts, reason="vwma_up"))
            pos, count = 1, count + 1
        elif short_ok and (pos == 0 or (pos == -1 and count < cap)):
            sigs.append(Signal(side="short", kind="entry", price=c, time=ts, reason="vwma_down"))
            pos, count = -1, count + 1
        state["pos"], state["count"] = pos, count
        if not sigs:
            return None
        return sigs[0] if len(sigs) == 1 else sigs
