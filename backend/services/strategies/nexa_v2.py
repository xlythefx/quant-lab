"""
Nexa V2 — the trimmed-down Nexa (Nov 2026 study on Corrected Gold).

Why it exists: a drop-one / nudge test of the original Nexa (nexa.py) showed
only the VWMA check doing real work. The cloud was inert, MACD repeated what
VWMA already says, and the RSI gate slightly hurt. V2 keeps:

  Entry (long):  close above the VWMA, on a bar whose volume beats its average
                 x vol_mult (optional), and (optional) above the long-term
                 daily trend. Short is the mirror image; shorts are OFF by default.
  Exit:          exit_mode "vwma"     -> close crosses back below the VWMA (quick)
                 exit_mode "opposite" -> the full opposite entry signal must fire,
                                         i.e. below VWMA AND a volume spike (slow,
                                         how the original Nexa exits)
  Safety stop:   optional; close beyond entry -/+ atr_mult x ATR(14) taken at
                 the signal bar. The engine applies it (via the `atr` column).
  Trend filter:  optional; the bar's close vs the SMA of the last trend_days
                 COMPLETED daily closes (UTC days). Causal: today's partial day
                 is never used. RESEARCH ONLY for now — a live runner loads at
                 most 1,000 bars on start, which is far less than 200 days on
                 15m, so with the filter on a live rule would block entries
                 until it had built up enough days.
  Weekends:      optional skip_weekends, same rule as Nexa: no NEW trade placed
                 on Sat/Sun UTC; exits still run.

The original nexa.py is left untouched as the faithful Elias port / benchmark.
Built-in presets = the four versions compared in the study.
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from services.strategies.base import (
    Strategy, StrategyMeta, ParamSpec, ParamType, Signal, OverlaySpec,
)

ATR_LENGTH = 14   # fixed on purpose: only the multiple is a setting

_EXIT_MODES = [
    {"value": "vwma",     "label": "Quick: close crosses back through the VWMA"},
    {"value": "opposite", "label": "Slow: full opposite signal (VWMA + volume spike)"},
]


def _vwma(close: pd.Series, volume: pd.Series, length: int) -> pd.Series:
    pv = (close * volume).rolling(length).sum()
    vsum = volume.rolling(length).sum().replace(0, np.nan)
    return pv / vsum


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, length: int) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([(high - low).abs(), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / length, adjust=False).mean()


def _daily_trend(time_s: pd.Series, close: pd.Series, days: int) -> pd.Series:
    """Per bar: SMA of the last `days` completed UTC daily closes (NaN until enough)."""
    day = pd.to_datetime(time_s.astype("int64"), unit="s").dt.floor("D")
    dclose = close.groupby(day.to_numpy()).last()
    sma = dclose.rolling(days).mean().shift(1)          # through yesterday only
    return pd.Series(day.map(sma).to_numpy(dtype=float), index=close.index)


class NexaV2Strategy(Strategy):
    PARAM_SCHEMA = [
        ParamSpec("vwma_length", ParamType.INT, 168, min=10, max=600, step=1, group="VWMA",
                  description="Bars in the volume-weighted average. Long needs the close above it, "
                              "short below."),

        ParamSpec("use_volume_filter", ParamType.BOOL, True, group="Volume",
                  description="On = an entry needs bar volume above its average x vol_mult."),
        ParamSpec("vol_length", ParamType.INT, 50, min=5, max=300, step=1, group="Volume",
                  description="Bars in the rolling average volume."),
        ParamSpec("vol_mult", ParamType.FLOAT, 1.2, min=0.5, max=5.0, step=0.05, group="Volume",
                  description="Bar volume must exceed the average x this."),

        ParamSpec("exit_mode", ParamType.SELECT, "vwma", group="Exit", options=_EXIT_MODES,
                  description="Quick = leave as soon as the close is back on the wrong side of the "
                              "VWMA. Slow = wait for the full opposite signal (the original Nexa way)."),

        ParamSpec("atr_stop", ParamType.BOOL, False, group="Stop",
                  description="On = safety stop: exit when the close moves atr_mult x ATR(14) against "
                              "the entry. ATR = the average bar range lately."),
        ParamSpec("atr_mult", ParamType.FLOAT, 6.0, min=1.0, max=20.0, step=0.5, group="Stop",
                  description="Stop distance in ATRs. Wide on purpose: it is protection, not a target."),

        ParamSpec("trend_filter", ParamType.BOOL, False, group="Trend",
                  description="On = long only while the close is above the average of the last "
                              "trend_days daily closes (short only below). Research only: live loads "
                              "too little history to compute it on start."),
        ParamSpec("trend_days", ParamType.INT, 200, min=20, max=400, step=10, group="Trend",
                  description="Completed UTC days in the long-term average."),

        ParamSpec("skip_weekends", ParamType.BOOL, False, group="Schedule",
                  description="On = no NEW trades placed on Saturday or Sunday (UTC). Open trades "
                              "can still close."),

        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": False}, group="Direction",
                  description="Long only by default. Tick Short to trade the mirror image too."),

        # No pyramiding setting: both engines default to 1 position at a time,
        # which is also what live does.
        ParamSpec("risk_pct", ParamType.FLOAT, 20.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Crypto/spot: position size as % of equity per trade."),
        ParamSpec("contracts", ParamType.INT, 1, min=1, max=100, step=1, group="Risk",
                  description="Futures: contracts per trade (1 GC = 100 oz)."),
    ]

    META = StrategyMeta(
        id="nexa_v2",
        name="Nexa V2",
        description=("Trimmed Nexa: VWMA side + volume spike to enter; quick VWMA exit by default. "
                     "Optional safety stop, 200-day trend filter, weekend skip and shorts."),
        schema=PARAM_SCHEMA,
        guide=(
            "A simpler Nexa. Testing the original on gold showed only its VWMA check did real "
            "work, so V2 keeps that plus the volume check and drops the cloud, MACD and RSI.\n\n"
            "- Buys (long) when: the close is above the 168-bar VWMA (an average weighted by "
            "volume) and volume is above 1.2x its 50-bar average.\n"
            "- Sells short when: off by default; the mirror image.\n"
            "- Closes the trade when: the close falls back below the VWMA (Quick exit, default), "
            "or only on the full opposite signal (Slow exit).\n"
            "- Stop loss: optional, 6x ATR by default (ATR = average bar range lately).\n\n"
            "Good to know: the presets are the four versions from the Nov 2026 gold study. "
            "The trend filter is research-only for now (live can't load 200 days of history)."
        ),
    )

    PRESETS = {
        "1 · Lean (slow exit)":          {"exit_mode": "opposite"},
        "2 · Quick Exit (default)":      {"exit_mode": "vwma"},
        "3 · Guarded (safety stop)":     {"exit_mode": "vwma", "atr_stop": True, "atr_mult": 6.0},
        "4 · Trend (200-day filter)":    {"exit_mode": "vwma", "trend_filter": True, "trend_days": 200},
    }

    OVERLAYS = [
        OverlaySpec("vwma", "VWMA", from_column="vwma", color="#fbbf24", line_width=2),
        OverlaySpec("trend", "Trend (daily SMA)", from_column="trend_level", color="#60a5fa", line_width=1),
        OverlaySpec("atr_stop", "ATR stop", from_column="stop_price", color="#f87171", line_width=1),
    ]

    # ---- shared condition math ----------------------------------------
    def _signals(self, df: pd.DataFrame) -> dict:
        """Per-bar raw conditions (position state NOT applied, sides NOT applied)."""
        p = self.p
        close = df["close"].astype(float)
        high = df["high"].astype(float)
        low = df["low"].astype(float)
        vol = df["volume"].astype(float) if "volume" in df.columns else pd.Series(1.0, index=df.index)

        vwma = _vwma(close, vol, int(p["vwma_length"]))
        vol_avg = vol.rolling(int(p["vol_length"])).mean()
        valid = vwma.notna() & vol_avg.notna()
        vol_ok = (vol > vol_avg * float(p["vol_mult"])) if bool(p["use_volume_filter"]) \
            else pd.Series(True, index=df.index)
        above = valid & (close > vwma)
        below = valid & (close < vwma)

        if bool(p["trend_filter"]) and "time" in df.columns:
            trend = _daily_trend(df["time"], close, int(p["trend_days"]))
            t_up, t_dn = (close > trend), (close < trend)      # NaN -> False: blocks entries
        else:
            trend = pd.Series(np.nan, index=df.index)
            t_up = t_dn = pd.Series(True, index=df.index)

        long_raw = (above & vol_ok & t_up).fillna(False).astype(bool)
        short_raw = (below & vol_ok & t_dn).fillna(False).astype(bool)
        if p["exit_mode"] == "opposite":
            exit_long = (below & vol_ok).fillna(False).astype(bool)
            exit_short = (above & vol_ok).fillna(False).astype(bool)
        else:
            exit_long, exit_short = below.astype(bool), above.astype(bool)

        return dict(long_raw=long_raw, short_raw=short_raw, exit_long=exit_long, exit_short=exit_short,
                    entry_ok=self._entry_allowed(df), vwma=vwma, trend=trend,
                    atr=_atr(high, low, close, ATR_LENGTH))

    def _entry_allowed(self, df: pd.DataFrame) -> pd.Series:
        """False where skip_weekends blocks a NEW entry. A signal is acted on at
        its bar's close (= next bar's open time); that moment must not be Sat/Sun UTC."""
        if not bool(self.p.get("skip_weekends", False)) or "time" not in df.columns:
            return pd.Series(True, index=df.index)
        t = df["time"].astype("int64")
        step = int(np.median(np.diff(t.to_numpy()))) if len(t) > 1 else 0
        dow = pd.to_datetime(t + step, unit="s").dt.dayofweek
        return pd.Series((dow < 5).to_numpy(), index=df.index)

    # ---- vectorized (backtest) ----------------------------------------
    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        s = self._signals(out)
        p = self.p
        sides = p["sides"]
        cond_long = (s["long_raw"] & s["entry_ok"]) if sides.get("long") else pd.Series(False, index=out.index)
        cond_short = (s["short_raw"] & s["entry_ok"]) if sides.get("short") else pd.Series(False, index=out.index)

        # Position walk for chart markers + stop line. Mirrors the engine: a
        # signal at bar t fills at bar t+1's open; exits are handled before
        # entries on the same bar, so an exit and a fresh entry can share a bar.
        n = len(out)
        ent_l, ent_s = np.zeros(n, bool), np.zeros(n, bool)
        ex_l, ex_s = np.zeros(n, bool), np.zeros(n, bool)
        stop_line = np.full(n, np.nan)
        lc, sc = cond_long.to_numpy(), cond_short.to_numpy()
        xl, xs = s["exit_long"].to_numpy(), s["exit_short"].to_numpy()
        op, cl = out["open"].to_numpy(float), out["close"].to_numpy(float)
        atr = s["atr"].to_numpy(float)
        stop_on, mult = bool(p["atr_stop"]), float(p["atr_mult"])
        pos, entry_p, atr_e, pending = 0, np.nan, np.nan, False
        for t in range(n):
            if pending:                      # last bar's signal fills at this open
                entry_p, pending = op[t], False
            stop = entry_p - pos * mult * atr_e if (stop_on and pos and np.isfinite(atr_e)) else np.nan
            if pos and np.isfinite(stop):
                stop_line[t] = stop
            if pos == 1 and (xl[t] or (np.isfinite(stop) and cl[t] <= stop)):
                ex_l[t], pos = True, 0
            elif pos == -1 and (xs[t] or (np.isfinite(stop) and cl[t] >= stop)):
                ex_s[t], pos = True, 0
            if pos == 0:
                if lc[t]:
                    ent_l[t], pos, atr_e, pending = True, 1, atr[t], True
                elif sc[t]:
                    ent_s[t], pos, atr_e, pending = True, -1, atr[t], True

        out["entry_long"], out["entry_short"] = ent_l, ent_s
        out["exit_long"], out["exit_short"] = ex_l, ex_s
        out["stop_price"] = stop_line
        out["vwma"] = s["vwma"]
        out["trend_level"] = s["trend"]
        # Engine columns (both engines read these).
        out["cond_long"] = cond_long.astype(bool)
        out["cond_short"] = cond_short.astype(bool)
        out["bar_exit_long"] = s["exit_long"]
        out["bar_exit_short"] = s["exit_short"]
        if stop_on:                          # engine applies the stop only when `atr` exists
            out["atr"] = s["atr"]
        return out

    # ---- on_candle (live) ---------------------------------------------
    def warmup_bars(self) -> int:
        p = self.p
        return max(int(p["vwma_length"]), int(p["vol_length"]), 5 * ATR_LENGTH) + 10

    def _buffer_cap(self, buf: list) -> int:
        cap = 2 * self.warmup_bars()
        if bool(self.p["trend_filter"]) and len(buf) > 1:
            step = max(60, buf[-1]["time"] - buf[-2]["time"])
            cap = max(cap, int((int(self.p["trend_days"]) + 3) * 86400 / step) + 10)
        return cap

    def on_candle(self, candle: dict, state: dict):
        if not bool(candle.get("isClosed", False)):
            return None
        p = self.p
        buf = state.setdefault("buf", [])
        buf.append({k: float(candle.get(k, 0.0)) for k in ("open", "high", "low", "close", "volume")})
        buf[-1]["time"] = int(candle["time"])
        cap = self._buffer_cap(buf)
        if len(buf) > cap:
            del buf[: len(buf) - cap]

        pos = state.get("pos", 0)
        if state.pop("pending", False) and pos:
            state["entry_p"] = float(candle["open"])     # the previous signal filled at this open
        if len(buf) < self.warmup_bars():
            return None

        df = pd.DataFrame(buf)
        s = self._signals(df)
        c, ts = float(df["close"].iloc[-1]), int(df["time"].iloc[-1])
        out: list[Signal] = []

        if pos:
            entry_p, atr_e = state.get("entry_p", np.nan), state.get("atr_e", np.nan)
            stop = (entry_p - pos * float(p["atr_mult"]) * atr_e
                    if bool(p["atr_stop"]) and np.isfinite(entry_p) and np.isfinite(atr_e) else np.nan)
            if pos == 1:
                hit = np.isfinite(stop) and c <= stop
                if bool(s["exit_long"].iloc[-1]) or hit:
                    out.append(Signal(side="long", kind="exit", price=c, time=ts,
                                      reason="atr_stop" if hit and not s["exit_long"].iloc[-1] else "vwma_exit"))
                    pos = 0
            else:
                hit = np.isfinite(stop) and c >= stop
                if bool(s["exit_short"].iloc[-1]) or hit:
                    out.append(Signal(side="short", kind="exit", price=c, time=ts,
                                      reason="atr_stop" if hit and not s["exit_short"].iloc[-1] else "vwma_exit"))
                    pos = 0

        if pos == 0 and bool(s["entry_ok"].iloc[-1]):
            side = None
            if p["sides"].get("long") and bool(s["long_raw"].iloc[-1]):
                side = "long"
            elif p["sides"].get("short") and bool(s["short_raw"].iloc[-1]):
                side = "short"
            if side:
                pos = 1 if side == "long" else -1
                state["atr_e"] = float(s["atr"].iloc[-1])
                state["entry_p"] = np.nan
                state["pending"] = True
                out.append(Signal(side=side, kind="entry", price=c, time=ts, reason=f"v2_{side}"))

        state["pos"] = pos
        if not out:
            return None
        return out[0] if len(out) == 1 else out
