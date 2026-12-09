"""
ORB Matnifog V1 - an opening-range breakout from Matnifog's (a quant's) idea, written
down with the user on Dec 04, 2026.

Plain-English rule set:

  1. The box: the high and low of the first `range_minutes` (30) after the open (09:30
     New York by default, with daylight saving, Mon-Fri only).
  2. The break: after the box is finished, the FIRST candle that CLOSES above the box
     makes the day a long setup; the first close below makes it a short setup. That
     first break locks the direction for the day.
  3. Entry, picked with `entry_mode`:
       - breakout     buy (sell) at the next candle's open, right after the break candle.
       - edge_retest  after the break, wait for a LATER candle that touches the box top
                      (bottom for shorts) AND closes back on the breakout side of it.
                      Buy at the next open.
       - mid_retest   after the break, wait for a LATER candle that touches the middle of
                      the box AND closes back on the breakout side of it (same level
                      whichever way it broke). Buy at the next open, still in the
                      breakout's direction.
     The break candle itself is never its own retest. If a candle closes beyond the
     OTHER side of the box before the retest, the breakout has failed: no trade that day.
  4. Stop: the box low for longs, the box high for shorts.
  5. Target: `rr` x risk from the REAL entry price (the fill candle's open), where risk =
     entry - stop (long) or stop - entry (short). 1.0 = a 1:1 trade.
  6. Flat at the close-out time (16:00 New York) if neither is hit. One trade per day;
     no retest = no trade.

Honesty rules (same as orb_tv_person1_v1.py):
  - Signals are known only at a candle's CLOSE, so trades fill at the NEXT candle's open.
    Live alerts also fire at the close and the acceptor buys at market, so there is no
    "resting order at the level" here - that is what live can actually do.
  - The target is set on the fill candle from its own open (known the moment it opens).
    If that open is already at/through the stop (a gap), the trade is stopped out at that
    open on the spot - live would have bought too, so it is booked, not skipped.
  - Stop and target touched in the same candle: the STOP wins (worst case). A gap
    through a level fills at the open, never at the level.
  - The close-out candle is found from the clock (start + candle length), not by peeking
    at the next candle. If that candle never came (a half-day), the trade is closed at
    the OPEN of the first candle past the close-out time.
  - Candle length = the smallest gap between candles seen SO FAR, as live sees it.
  - A candle belongs to the box when its START time is inside the box window. Run on 5m
    candles: the box is then six candles and "the first 5m candle to break" is literal.

Engine contract (both sim loops - backtest_engine and portfolio_runner):
  cond_long / cond_short           entry signal at bar t's close -> fill at t+1 open
  bar_exit_long / bar_exit_short   exit decided on bar t
  exit_fill_long / exit_fill_short the exact stop/target fill for that exit (gap-protected);
                                   NaN = next bar's open (the day-end close-out)
No `atr` column and no `atr_mult` param, so the engines' built-in ATR stop stays off.
Live (on_candle) runs the SAME per-bar rule function, so live and backtest decide on the
same bars. Live can only act at a bar's close, so a stop/target exit is sent at the close
of the bar that touched it (the backtest books it at the touched level).
"""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from typing import Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from services.strategies.base import (
    Strategy, StrategyMeta, ParamSpec, ParamType, Signal, OverlaySpec,
)

_TIMEZONES = ["America/New_York", "Europe/London", "Europe/Berlin", "Asia/Tokyo",
              "Asia/Shanghai", "Etc/UTC"]
_MODES = ("breakout", "edge_retest", "mid_retest")
_EPOCH = date(1970, 1, 1)


class OrbMatnifogV1(Strategy):
    PARAM_SCHEMA = [
        # ---- Opening range ----
        ParamSpec("timezone", ParamType.SELECT, "America/New_York", group="Opening Range",
                  options=[{"value": z, "label": z} for z in _TIMEZONES],
                  description="Clock for every time below, with daylight saving. Default New "
                              "York = the US stock open. Weekends (in this clock) never trade."),
        ParamSpec("open_hour", ParamType.INT, 9, min=0, max=23, step=1, group="Opening Range",
                  description="Hour the box starts (in the timezone above). 9 = 09:xx."),
        ParamSpec("open_minute", ParamType.INT, 30, min=0, max=55, step=5, group="Opening Range",
                  description="Minute the box starts. Default 09:30."),
        ParamSpec("range_minutes", ParamType.INT, 30, min=5, max=120, step=5, group="Opening Range",
                  description="How long the box lasts. Default 30 = 09:30-10:00. Run on 5m "
                              "candles so the break is checked candle by candle."),
        # ---- Entry ----
        ParamSpec("entry_mode", ParamType.SELECT, "breakout", group="Entry",
                  options=[
                      {"value": "breakout", "label": "Breakout"},
                      {"value": "edge_retest", "label": "Breakout + retest of the box edge"},
                      {"value": "mid_retest", "label": "Breakout + retest of the box middle"},
                  ],
                  description="Breakout: enter right after the first candle that closes outside "
                              "the box. Edge retest: wait for a later candle to touch the broken "
                              "edge and close back outside. Middle retest: wait for a later "
                              "candle to touch the box middle and close back on the breakout "
                              "side. Always in the breakout's direction."),
        # ---- Exits ----
        ParamSpec("rr", ParamType.FLOAT, 1.0, min=0.25, max=5.0, step=0.25, group="Exits",
                  description="Target in R: this many times the risk (entry to stop), "
                              "measured from the real entry price. 1.0 = a 1:1 trade."),
        ParamSpec("flat_hour", ParamType.INT, 16, min=0, max=23, step=1, group="Exits",
                  description="Close-out hour (same clock). Any open trade is closed at the open "
                              "of the first candle at/after this time. Default 16:00 = US close."),
        ParamSpec("flat_minute", ParamType.INT, 0, min=0, max=55, step=5, group="Exits",
                  description="Close-out minute."),
        # ---- Direction ----
        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": True}, group="Direction",
                  description="Long = trade breaks above the box, Short = breaks below it. The "
                              "first break decides the day, so a break on a side that is off "
                              "means no trade that day."),
        # ---- Sizing (crypto uses risk_pct, futures use contracts; one trade at a time) ----
        ParamSpec("risk_pct", ParamType.FLOAT, 3.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Crypto/spot sizing: notional = equity x risk_pct / entry price."),
        ParamSpec("contracts", ParamType.INT, 1, min=1, max=100, step=1, group="Risk",
                  description="Futures sizing: number of contracts (risk_pct is inert on futures)."),
        ParamSpec("pyramiding", ParamType.INT, 1, min=1, max=1, step=1, group="Risk",
                  description="Fixed at 1 - one trade per day, never stacked."),
    ]

    META = StrategyMeta(
        id="orb_matnifog_v1",
        name="ORB Matnifog V1",
        description=("Opening-range breakout (Matnifog): box = the first 30 min after 09:30 "
                     "New York; trade the first 5m close outside it, or its retest of the box "
                     "edge / middle; stop at the other side of the box, 1:1 target, flat at "
                     "16:00. One trade/day, no look-ahead."),
        schema=PARAM_SCHEMA,
        guide=(
            "Matnifog's opening-range breakout. It marks the high and low of the first 30 "
            "minutes after 09:30 New York time (the 'box'), then trades the first break of "
            "that box once per weekday. Run it on 5m candles.\n\n"
            "- Buys (long) when: the first 5m candle after 10:00 to close outside the box "
            "closes ABOVE it. Entry at the next candle's open (or, with a retest entry, after "
            "a later candle touches the box top / box middle and closes back above it).\n"
            "- Sells short when: the mirror image below the box.\n"
            "- Stop loss: the other side of the box (box low for longs, box high for shorts).\n"
            "- Target: 1R - the same distance as entry to stop, the other way, from the real "
            "entry price. If one candle touches both, the stop is assumed.\n"
            "- Closes any open trade at 16:00 New York.\n\n"
            "Good to know: one trade per day; the first break decides the direction; if price "
            "closes through the other side of the box before a retest, that day is skipped. "
            "Times follow New York with daylight saving; weekends never trade."
        ),
    )

    OVERLAYS = [
        OverlaySpec("orb_high", "Box high", from_column="orb_high_disp",
                    color="#22c55e", line_width=2),
        OverlaySpec("orb_low", "Box low", from_column="orb_low_disp",
                    color="#ef4444", line_width=2),
        OverlaySpec("orb_mid", "Box middle", from_column="orb_mid_disp",
                    color="#94a3b8", line_width=1, line_style="dashed"),
        OverlaySpec("orb_target", "Target", from_column="target_price",
                    color="#a855f7", line_width=1, line_style="dashed"),
        OverlaySpec("orb_stop", "Stop", from_column="stop_price",
                    color="rgba(239,68,68,0.85)", line_width=1, line_style="dashed"),
    ]

    # ---- settings ------------------------------------------------------
    def _cfg(self) -> SimpleNamespace:
        cfg = getattr(self, "_cfg_cache", None)
        if cfg is not None:
            return cfg
        p = self.p
        tz = p["timezone"] if p["timezone"] in _TIMEZONES else "America/New_York"
        start = int(p["open_hour"]) * 60 + int(p["open_minute"])
        end = min(start + int(p["range_minutes"]), 24 * 60)
        sides = p["sides"] or {}
        cfg = SimpleNamespace(
            tz=ZoneInfo(tz),
            range_start=start,
            range_end=end,
            flat=int(p["flat_hour"]) * 60 + int(p["flat_minute"]),
            mode=p["entry_mode"] if p["entry_mode"] in _MODES else "breakout",
            rr=max(0.01, float(p["rr"])),
            long_on=bool(sides.get("long")),
            short_on=bool(sides.get("short")),
        )
        self._cfg_cache = cfg
        return cfg

    # ---- the per-bar rules (shared by backtest and live) ------------------
    @staticmethod
    def _signal(st: dict, mode: str, hi: float, lo: float,
                h: float, l: float, c: float) -> Optional[str]:
        """Entry signal at this bar's close: 'long' | 'short' | None. The day's breakout
        direction lives in st['dir']: None (no break yet), 'long', 'short' or 'failed'."""
        d = st.get("dir")
        if d is None:
            if c > hi:
                st["dir"] = "long"
            elif c < lo:
                st["dir"] = "short"
            else:
                return None
            # Breakout mode trades the break bar; the retest modes never count it as its
            # own retest.
            return st["dir"] if mode == "breakout" else None
        if mode == "breakout" or d == "failed":
            return None

        mid = (hi + lo) / 2.0
        if d == "long":
            if c < lo:                              # closed through the other side: failed
                st["dir"] = "failed"
                return None
            level = hi if mode == "edge_retest" else mid
            return "long" if (l <= level and c >= level) else None
        if c > hi:
            st["dir"] = "failed"
            return None
        level = lo if mode == "edge_retest" else mid
        return "short" if (h >= level and c <= level) else None

    def _step(self, st: dict, ts: int, o: float, h: float, l: float, c: float,
              tod: int, wd: int, day: int):
        """Run one CLOSED bar through the rules. `tod` = minutes after midnight and `wd` =
        weekday (Mon=0) of the bar's START in the strategy clock; `day` = that clock's date
        as days since 1970-01-01.

        Returns (event, stop_shown, target_shown, box) where event is None or
        (kind 'entry'|'exit', side, reason, exit_fill). exit_fill is the backtest's exact
        exit price (NaN = next bar's open). Entry and exit can never fall on one bar (one
        trade per day), so one event is enough."""
        cfg = self._cfg()

        # Bar length = the smallest gap seen so far (a missing bar can't inflate it).
        prev_ts = st.get("prev_ts")
        if prev_ts is not None and ts > prev_ts:
            gap = ts - prev_ts
            bs = st.get("bar_sec")
            st["bar_sec"] = gap if bs is None else min(bs, gap)
        st["prev_ts"] = ts

        if st.get("day") != day:                    # new day in the strategy clock
            st.update(day=day, box_hi=None, box_lo=None, dir=None, traded=False)

        weekday = wd < 5
        in_range = weekday and cfg.range_start <= tod < cfg.range_end
        in_trade = weekday and cfg.range_end <= tod < cfg.flat
        bs = st.get("bar_sec")
        last_bar = in_trade and bs is not None and tod + bs / 60.0 >= cfg.flat

        if in_range:
            st["box_hi"] = h if st.get("box_hi") is None else max(st["box_hi"], h)
            st["box_lo"] = l if st.get("box_lo") is None else min(st["box_lo"], l)

        event = None
        stop_shown = tgt_shown = np.nan
        pos = st.get("pos", 0)
        if pos != 0:
            stop = st["stop"]
            if not st.get("filled"):
                # The fill bar: its open is the entry price, so the R target is set now.
                # Risk <= 0 (opened at/through the stop) leaves no target; the stop check
                # below then closes the trade at this open.
                risk = (o - stop) if pos == 1 else (stop - o)
                st["target"] = (o + cfg.rr * risk if pos == 1 else o - cfg.rr * risk) \
                    if risk > 0 else None
                st["filled"] = True
            tgt = st.get("target")
            stop_shown = stop
            tgt_shown = np.nan if tgt is None else tgt
            side = "long" if pos == 1 else "short"
            if not in_trade:
                # Already past the close-out at this bar's OPEN (the bar before it never
                # came, e.g. a half-day): out at the open, before this bar's high/low.
                event = ("exit", side, "day_end", o)
            elif pos == 1:
                if l <= stop:                                   # stop first (worst case)
                    event = ("exit", "long", "stop", min(stop, o))
                elif tgt is not None and h >= tgt:
                    event = ("exit", "long", "target", max(tgt, o))
                elif last_bar:
                    event = ("exit", "long", "day_end", np.nan)
            else:
                if h >= stop:
                    event = ("exit", "short", "stop", max(stop, o))
                elif tgt is not None and l <= tgt:
                    event = ("exit", "short", "target", min(tgt, o))
                elif last_bar:
                    event = ("exit", "short", "day_end", np.nan)
            if event is not None:
                st.update(pos=0, stop=None, target=None, filled=False)

        hi, lo = st.get("box_hi"), st.get("box_lo")
        box = (hi, lo) if (in_trade and hi is not None and hi > lo) else None
        if box is not None and not st.get("traded") and st.get("pos", 0) == 0 and event is None:
            go = self._signal(st, cfg.mode, hi, lo, h, l, c)
            side_on = (go == "long" and cfg.long_on) or (go == "short" and cfg.short_on)
            if go and side_on and not last_bar:
                if go == "long":
                    st.update(pos=1, stop=lo, target=None, filled=False, traded=True)
                else:
                    st.update(pos=-1, stop=hi, target=None, filled=False, traded=True)
                event = ("entry", go, "orb_" + cfg.mode, np.nan)

        return event, stop_shown, tgt_shown, box

    # ---- vectorized (backtest) ------------------------------------------
    def vectorized(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        n = len(out)
        cfg = self._cfg()

        time_a = out["time"].to_numpy(dtype=np.int64)
        o_a = out["open"].to_numpy(dtype=float)
        h_a = out["high"].to_numpy(dtype=float)
        l_a = out["low"].to_numpy(dtype=float)
        c_a = out["close"].to_numpy(dtype=float)

        # Strategy clock for every bar (DST-aware), from the bar's own start time only.
        local = pd.to_datetime(time_a, unit="s", utc=True).tz_convert(cfg.tz)
        tod_a = (local.hour * 60 + local.minute).to_numpy()
        wd_a = local.dayofweek.to_numpy()
        day_a = np.asarray((local.tz_localize(None).normalize()
                            - pd.Timestamp("1970-01-01")).days, dtype=np.int64)

        cond_long = np.zeros(n, dtype=bool)
        cond_short = np.zeros(n, dtype=bool)
        bar_exit_long = np.zeros(n, dtype=bool)
        bar_exit_short = np.zeros(n, dtype=bool)
        exit_fill_long = np.full(n, np.nan)
        exit_fill_short = np.full(n, np.nan)
        stop_price = np.full(n, np.nan)
        target_price = np.full(n, np.nan)
        orb_high = np.full(n, np.nan)
        orb_low = np.full(n, np.nan)

        st: dict = {}
        for t in range(n):
            ev, stop_shown, tgt_shown, box = self._step(
                st, int(time_a[t]), o_a[t], h_a[t], l_a[t], c_a[t],
                int(tod_a[t]), int(wd_a[t]), int(day_a[t]))
            stop_price[t] = stop_shown
            target_price[t] = tgt_shown
            if box is not None:
                orb_high[t], orb_low[t] = box
            if ev is None:
                continue
            kind, side, _reason, fill = ev
            if kind == "entry":
                (cond_long if side == "long" else cond_short)[t] = True
            elif side == "long":
                bar_exit_long[t] = True
                exit_fill_long[t] = fill
            else:
                bar_exit_short[t] = True
                exit_fill_short[t] = fill

        # Chart markers on the FILL bar (signal at t's close -> trade at t+1's open).
        entry_long = np.zeros(n, dtype=bool)
        entry_short = np.zeros(n, dtype=bool)
        exit_long = np.zeros(n, dtype=bool)
        exit_short = np.zeros(n, dtype=bool)
        entry_long[1:] = cond_long[:-1]
        entry_short[1:] = cond_short[:-1]
        exit_long[1:] = bar_exit_long[:-1]
        exit_short[1:] = bar_exit_short[:-1]

        out["entry_long"] = entry_long
        out["entry_short"] = entry_short
        out["exit_long"] = exit_long
        out["exit_short"] = exit_short
        out["stop_price"] = stop_price
        out["target_price"] = target_price
        out["cond_long"] = cond_long
        out["cond_short"] = cond_short
        out["bar_exit_long"] = bar_exit_long
        out["bar_exit_short"] = bar_exit_short
        out["exit_fill_long"] = exit_fill_long
        out["exit_fill_short"] = exit_fill_short
        out["orb_high_disp"] = orb_high
        out["orb_low_disp"] = orb_low
        out["orb_mid_disp"] = (orb_high + orb_low) / 2.0
        return out

    # ---- on_candle (live) -------------------------------------------------
    def on_candle(self, candle: dict, state: dict) -> Optional[Signal]:
        """Live: the same _step as the backtest, one closed bar at a time. The box, the
        breakout direction, the open trade's stop/target all live in `state`, so a restart
        keeps them."""
        if not bool(candle.get("isClosed", False)):
            return None
        cfg = self._cfg()
        ts = int(candle["time"])
        local = datetime.fromtimestamp(ts, tz=cfg.tz)
        ev, _stop, _tgt, _box = self._step(
            state, ts, float(candle["open"]), float(candle["high"]),
            float(candle["low"]), float(candle["close"]),
            local.hour * 60 + local.minute, local.weekday(), (local.date() - _EPOCH).days)
        if ev is None:
            return None
        kind, side, reason, _fill = ev
        return Signal(side=side, kind=kind, price=float(candle["close"]), time=ts, reason=reason)

    def reset_position(self, state: dict) -> None:
        # After the live warm-up replay: forget a replayed trade. `traded` and `dir` stay as
        # they are, so a day whose signal already passed during warm-up doesn't trade late.
        state.update(pos=0, stop=None, target=None, filled=False)
