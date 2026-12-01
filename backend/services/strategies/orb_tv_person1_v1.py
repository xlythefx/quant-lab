"""
ORB Strategy (TV) Person 1 V1 — a strategy built from the TradingView INDICATOR "ORB"
(© amitgandhinz, //@version=5, MPL 2.0), as handed over by "Person 1".

The Pine is an indicator: it draws the opening-range box, its price targets, and labels
"Breakout - wait for retest", "Retest" and "Failed Retest", but it never trades. This file
turns those labels into trades. The trade rules (what the Pine does not say) were chosen
by the user on Dec 01, 2026: enter on the retest, exit at the target / the opposite box
edge / the day-end close-out, one trade per day.

Plain-English rule set:

  1. Opening range ("the box"): the high and low of the first `range_minutes` after the
     open (09:30 New York by default, Mon-Fri only - the Pine's ":23456").
  2. After the box is finished, until the close-out time (16:00 New York), watch for an
     entry signal. `entry_mode` picks which of the indicator's signals is the trigger:
       - retest   (default) the indicator's "Breakout + Retest": a 3-bar confirmed break
                  out of the box ("Breakout, wait for retest"), then a bar that dips back
                  to the box edge and closes back outside it ("Retest") -> trade in the
                  breakout's direction. A close back inside the box first ("Failed
                  Retest") cancels the setup.
       - breakout enter on the 3-bar confirmed breakout itself.
       - cross    enter on any close through the box edge (the indicator's default alert).
  3. Exits, whichever comes first:
       - target   the indicator's price-target line: box edge +/- `target_mult` x box
                  height (0.5 = "PT 50%", 1.0 = "PT 100%"). 0 = no target.
       - stop     the opposite edge of the box (or its midpoint, `stop_at`).
       - day end  flat at the close-out time.
  4. One trade per day.

LOOK-AHEAD REMOVED (the reason this port differs from a naive copy of the Pine):
  - `timenow` / `isToday`: the Pine labels and alerts only on today's bars, so it behaves
    differently depending on when you look. Gone: every day follows the same rules.
  - Signals are known only at a bar's CLOSE, so trades fill at the NEXT bar's open (the
    engines' honest mode; Pine's process_orders_on_close = false).
  - No trade while the box is still forming; it is used only after its last bar closed.
  - Stop and target touched in the same bar: OHLC can't say which came first, so the
    STOP wins (worst case). A gap through a level fills at the open, never at the level.
  - The bar before the close-out is found from the clock (bar start + bar length), not by
    peeking at the next bar. The close-out fills at the next bar's open. If that bar never
    came (a futures half-day closes early), the trade is closed at the OPEN of the first
    bar past the close-out time - its start time is known the moment it opens.
  - The bar length is learned from the gaps between bars seen SO FAR (smallest gap), the
    same way live does it - no whole-file statistics.
  - The Pine's drawings into the future (box to bar_index + 1, labels at + 2) are
    cosmetic and ignored.
  Note: the app's "look-ahead" diagnostic toggle (engine-wide) still exists; leave it OFF
  for this strategy - its exit columns assume the honest next-bar entry.

Faithfulness notes vs the Pine:
  - Session clock = the chosen timezone WITH daylight saving (the Pine passes sTimeZone,
    default America/New_York, to time()). Unlike opening_range_breakout.py (fixed UTC).
  - A bar belongs to the range when its START time is inside the range window, like
    Pine's time(timeframe.period, session). On 15m bars a 5-minute range is the whole
    09:30 bar; use 5m bars for a real 5-minute range. On 1h bars a 09:30 open never forms
    a box (no bar starts at 09:30) - same as the Pine.
  - Fixed Pine quirk: its retest check ignores which side broke out (a break above could
    be "confirmed" by a retest of the bottom). Here a retest must match its breakout side.
  - The Pine carries yesterday's box overnight; this strategy only trades from the end of
    the range to the close-out of the same day.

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

# The Pine's timezone list (input "Timezone").
_TIMEZONES = ["America/New_York", "Europe/Amsterdam", "Europe/Berlin", "Asia/Kolkata",
              "Asia/Shanghai", "Asia/Tokyo", "Etc/UTC"]
_EPOCH = date(1970, 1, 1)


class OrbTvPerson1V1(Strategy):
    PARAM_SCHEMA = [
        # ---- Opening range ----
        ParamSpec("timezone", ParamType.SELECT, "America/New_York", group="Opening Range",
                  options=[{"value": z, "label": z} for z in _TIMEZONES],
                  description="Clock for every time below, with daylight saving. Default New "
                              "York = the US stock open. Weekends (in this clock) never trade."),
        ParamSpec("open_hour", ParamType.INT, 9, min=0, max=23, step=1, group="Opening Range",
                  description="Hour the opening range starts (in the timezone above). 9 = 09:xx."),
        ParamSpec("open_minute", ParamType.INT, 30, min=0, max=55, step=5, group="Opening Range",
                  description="Minute the opening range starts. Default 09:30."),
        ParamSpec("range_minutes", ParamType.INT, 15, min=5, max=120, step=5, group="Opening Range",
                  description="Length of the opening range (the Pine offers 5 / 15 / 30). The box "
                              "is never finer than one bar: on 15m bars, 5 still means the whole "
                              "first 15m bar. Use 5m bars for a true 5-minute range."),
        # ---- Entry ----
        ParamSpec("entry_mode", ParamType.SELECT, "retest", group="Entry",
                  options=[
                      {"value": "retest", "label": "Breakout + Retest"},
                      {"value": "breakout", "label": "Breakout only"},
                      {"value": "cross", "label": "Simple cross"},
                  ],
                  description="Which indicator signal opens the trade. Breakout + Retest: wait "
                              "for a 3-bar break out of the box, then enter when price dips back "
                              "to the edge and closes outside again. Breakout only: enter on the "
                              "3-bar break. Simple cross: enter on any close through the edge."),
        # ---- Exits ----
        ParamSpec("target_mult", ParamType.FLOAT, 1.0, min=0.0, max=5.0, step=0.25, group="Exits",
                  description="Profit target = box edge + this many box heights (the indicator's "
                              "PT lines: 0.5 = PT 50%, 1.0 = PT 100%). 0 = no target."),
        ParamSpec("stop_at", ParamType.SELECT, "opposite", group="Exits",
                  options=[
                      {"value": "opposite", "label": "Opposite edge of the box"},
                      {"value": "mid", "label": "Box midpoint"},
                  ],
                  description="Stop loss: the far side of the box (classic ORB) or its middle "
                              "(tighter). Hit = touched intrabar; filled at the level, or at the "
                              "open if price jumped past it."),
        ParamSpec("flat_hour", ParamType.INT, 16, min=0, max=23, step=1, group="Exits",
                  description="Close-out hour (same clock). Any open trade is closed at the open "
                              "of the first bar at/after this time. Default 16:00 = US close."),
        ParamSpec("flat_minute", ParamType.INT, 0, min=0, max=55, step=5, group="Exits",
                  description="Close-out minute."),
        # ---- Direction ----
        ParamSpec("sides", ParamType.SIDES, {"long": True, "short": True}, group="Direction",
                  description="Long = trade breaks above the box, Short = breaks below it."),
        # ---- Sizing (crypto uses risk_pct, futures use contracts; one trade at a time) ----
        ParamSpec("risk_pct", ParamType.FLOAT, 3.0, min=0.1, max=100.0, step=0.1, group="Risk",
                  description="Crypto/spot sizing: notional = equity x risk_pct / entry price."),
        ParamSpec("contracts", ParamType.INT, 1, min=1, max=100, step=1, group="Risk",
                  description="Futures sizing: number of contracts (risk_pct is inert on futures)."),
        ParamSpec("pyramiding", ParamType.INT, 1, min=1, max=1, step=1, group="Risk",
                  description="Fixed at 1 - one trade per day, never stacked."),
    ]

    META = StrategyMeta(
        id="orb_tv_person1_v1",
        name="ORB Strategy (TV) Person 1 V1",
        description=("Opening-range breakout from the TradingView 'ORB' indicator: box = the "
                     "first 15 min after 09:30 New York; enter on breakout + retest (or "
                     "breakout / cross); exit at the PT line, the opposite box edge, or "
                     "16:00. One trade/day, no look-ahead."),
        schema=PARAM_SCHEMA,
        guide=(
            "Built from the TradingView 'ORB' indicator (Person 1). It marks the high and low of "
            "the first 15 minutes after 09:30 New York time (the 'opening range' box), then "
            "trades the break of that box once per weekday.\n\n"
            "- Buys (long) when: price breaks above the box for 3 bars, then dips back to the "
            "top of the box and closes above it again (the 'retest'). Entry at the next bar's "
            "open.\n"
            "- Sells short when: the mirror image below the box.\n"
            "- Closes the trade when: price reaches the target (one box height beyond the "
            "edge), or 16:00 New York.\n"
            "- Stop loss: the opposite edge of the box. If the stop and the target are both "
            "touched in one bar, the stop is assumed.\n\n"
            "Good to know: one trade per day; times follow New York with daylight saving; "
            "weekends never trade. On 15m bars the box is the single 09:30 bar; use 5m for a "
            "finer box. 'Entry' can switch to the plain breakout or a simple close through the "
            "edge."
        ),
    )

    OVERLAYS = [
        OverlaySpec("orb_high", "ORB high", from_column="orb_high_disp",
                    color="#22c55e", line_width=2),
        OverlaySpec("orb_low", "ORB low", from_column="orb_low_disp",
                    color="#ef4444", line_width=2),
        OverlaySpec("orb_pt_up", "Target (up)", from_column="pt_up_disp",
                    color="#a855f7", line_width=1, line_style="dashed"),
        OverlaySpec("orb_pt_dn", "Target (down)", from_column="pt_dn_disp",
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
            mode=p["entry_mode"] if p["entry_mode"] in ("retest", "breakout", "cross") else "retest",
            tmult=max(0.0, float(p["target_mult"])),
            stop_mid=p["stop_at"] == "mid",
            long_on=bool(sides.get("long")),
            short_on=bool(sides.get("short")),
        )
        self._cfg_cache = cfg
        return cfg

    # ---- the per-bar rules (shared by backtest and live) ------------------
    def _signal(self, st: dict, cfg, hi: float, lo: float,
                h: float, l: float, c: float, p1: list, p2: list) -> Optional[str]:
        """The indicator's entry signal at this bar's close: 'long' | 'short' | None.
        Keeps the breakout -> retest state in st['wait']."""
        h1, l1, c1 = p1
        if cfg.mode == "cross":
            # ta.cross(close, level), split by direction: up through the top = long,
            # down through the bottom = short.
            if c > hi and c1 <= hi:
                return "long"
            if c < lo and c1 >= lo:
                return "short"
            return None

        h2, l2, c2 = p2
        # The Pine's 3-bar confirmed breakout (highCrossBO / lowCrossBO): two bars ago
        # closed through the edge, last bar stayed fully outside, this bar too.
        hi_bo = (l2 < hi and c2 > hi and l1 > hi and c1 > hi and c > l1 and l > hi)
        lo_bo = (h2 > lo and c2 < lo and h1 < lo and c1 < lo and c < h1 and h < lo)
        if cfg.mode == "breakout":
            return "long" if hi_bo else ("short" if lo_bo else None)

        # Breakout + Retest. Same order as the Pine: breakout, then retest, then failed
        # retest (which uses the waiting state from BEFORE this bar).
        before = st.get("wait")
        if hi_bo:
            st["wait"] = "long"
        elif lo_bo:
            st["wait"] = "short"
        wait = st.get("wait")
        if wait == "long" and c1 > hi and l <= hi and c >= hi:        # isRetestOrbHigh
            st["wait"] = None
            return "long"
        if wait == "short" and c1 < lo and h >= lo and c <= lo:       # isRetestOrbLow
            st["wait"] = None
            return "short"
        if wait == "long" and before == "long" and c1 > hi and c < hi:    # failedRetest
            st["wait"] = None
        elif wait == "short" and before == "short" and c1 < lo and c > lo:
            st["wait"] = None
        return None

    def _step(self, st: dict, ts: int, o: float, h: float, l: float, c: float,
              tod: int, wd: int, day: int):
        """Run one CLOSED bar through the rules. `tod` = minutes after midnight and `wd` =
        weekday (Mon=0) of the bar's START in the strategy clock; `day` = that clock's date
        as days since 1970-01-01.

        Returns (event, stop_shown, box) where event is None or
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
            st.update(day=day, box_hi=None, box_lo=None, wait=None, traded=False)

        weekday = wd < 5
        in_range = weekday and cfg.range_start <= tod < cfg.range_end
        in_trade = weekday and cfg.range_end <= tod < cfg.flat
        bs = st.get("bar_sec")
        last_bar = in_trade and bs is not None and tod + bs / 60.0 >= cfg.flat

        if in_range:
            st["box_hi"] = h if st.get("box_hi") is None else max(st["box_hi"], h)
            st["box_lo"] = l if st.get("box_lo") is None else min(st["box_lo"], l)

        event = None
        stop_shown = np.nan
        pos = st.get("pos", 0)
        if pos != 0:
            stop, tgt = st["stop"], st.get("target")
            stop_shown = stop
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
                st.update(pos=0, stop=None, target=None)

        hi, lo = st.get("box_hi"), st.get("box_lo")
        box = (hi, lo) if (in_trade and hi is not None and hi > lo) else None
        p1, p2 = st.get("p1"), st.get("p2")
        if box is not None and p1 is not None and p2 is not None:
            go = self._signal(st, cfg, hi, lo, h, l, c, p1, p2)
            side_on = (go == "long" and cfg.long_on) or (go == "short" and cfg.short_on)
            if (go and side_on and not st.get("traded") and not last_bar
                    and st.get("pos", 0) == 0 and event is None):
                rng = hi - lo
                if go == "long":
                    stop = (hi + lo) / 2.0 if cfg.stop_mid else lo
                    tgt = hi + cfg.tmult * rng if cfg.tmult > 0 else None
                    st.update(pos=1, stop=stop, target=tgt, traded=True)
                else:
                    stop = (hi + lo) / 2.0 if cfg.stop_mid else hi
                    tgt = lo - cfg.tmult * rng if cfg.tmult > 0 else None
                    st.update(pos=-1, stop=stop, target=tgt, traded=True)
                event = ("entry", go, "orb_" + cfg.mode, np.nan)

        st["p2"] = p1
        st["p1"] = [h, l, c]
        return event, stop_shown, box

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
        orb_high = np.full(n, np.nan)
        orb_low = np.full(n, np.nan)

        st: dict = {}
        for t in range(n):
            ev, stop_shown, box = self._step(
                st, int(time_a[t]), o_a[t], h_a[t], l_a[t], c_a[t],
                int(tod_a[t]), int(wd_a[t]), int(day_a[t]))
            stop_price[t] = stop_shown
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

        rng = orb_high - orb_low
        pt_on = cfg.tmult > 0
        out["entry_long"] = entry_long
        out["entry_short"] = entry_short
        out["exit_long"] = exit_long
        out["exit_short"] = exit_short
        out["stop_price"] = stop_price
        out["cond_long"] = cond_long
        out["cond_short"] = cond_short
        out["bar_exit_long"] = bar_exit_long
        out["bar_exit_short"] = bar_exit_short
        out["exit_fill_long"] = exit_fill_long
        out["exit_fill_short"] = exit_fill_short
        out["orb_high_disp"] = orb_high
        out["orb_low_disp"] = orb_low
        out["pt_up_disp"] = orb_high + cfg.tmult * rng if pt_on else np.nan
        out["pt_dn_disp"] = orb_low - cfg.tmult * rng if pt_on else np.nan
        return out

    # ---- on_candle (live) -------------------------------------------------
    def on_candle(self, candle: dict, state: dict) -> Optional[Signal]:
        """Live: the same _step as the backtest, one closed bar at a time. The box, the
        breakout/retest state, the open trade's stop/target and the last two bars all
        live in `state`, so a restart keeps them."""
        if not bool(candle.get("isClosed", False)):
            return None
        cfg = self._cfg()
        ts = int(candle["time"])
        local = datetime.fromtimestamp(ts, tz=cfg.tz)
        ev, _stop, _box = self._step(
            state, ts, float(candle["open"]), float(candle["high"]),
            float(candle["low"]), float(candle["close"]),
            local.hour * 60 + local.minute, local.weekday(), (local.date() - _EPOCH).days)
        if ev is None:
            return None
        kind, side, reason, _fill = ev
        return Signal(side=side, kind=kind, price=float(candle["close"]), time=ts, reason=reason)

    def reset_position(self, state: dict) -> None:
        # After the live warm-up replay: forget a replayed trade. `traded` stays as it is,
        # so a day whose signal already passed during warm-up doesn't trade late.
        state.update(pos=0, stop=None, target=None)
