"""
ORB Matnifog V3 - ORB Matnifog V2 (shorts only) with switchable exits: a break-even
close (armed by distance or by candles), or a stop moved to the entry.
Built Dec 10, 2026 with a 2R target; the target went back to 1R on Dec 11, 2026; the
switches came Dec 13, 2026, and the default became "break-even after 4 candles".
A time stop was tried the same day and removed (the user's call): it never helped.

DEFAULTS (Dec 13, 2026, picked on the 2 deployed coins, AVAX + GRT 5m Binance spot, the
middle of the steady area of a 248-setting sweep, zero cost, 1x in each coin):
  break-even CLOSE exit armed after 4 candles in the trade (the fill candle counts as 1),
  i.e. from 20 minutes in, a 5m close back above the entry exits at the next open.
  V2:            +222% total, worst drop -43 pts, Sharpe 1.21 (live-like fills: +178, -62)
  this default:  +157% total, worst drop -25 pts, Sharpe 1.36 (live-like fills: +125, -26)
  Candles 2-5 all give +144..+171 with drops -18..-27; 1 (= break-even from entry) +126.
  Nothing in the sweep made clearly MORE than V2: the gain is a calmer curve, not profit.
  Time stop: no help (best 48 candles = almost off). Stop moved to entry: good only at
  0.7R (= almost off), worse with live-like fills.
  "Live-like fills" = stop/target exits filled at the next candle's open, as QuantLab
  live sends them at the candle close; the break-even close exit is already filled so.

Everything else is V2 unchanged: box 09:30-10:00 New York, the first 5m close outside the
box decides the day, shorts only (an up-break day is a no-trade day), stop = the box high,
flat at 16:00, one trade per day.

What changes:
  1. Target: 1R by default, as V2 (it was 2R until Dec 11). R = the risk from the real
     entry (the fill candle's open) to the stop.
  2. Break-even close exit (on by default). Armed after `be_after_bars` candles (default),
     or, with be_arm_by = distance, once the trade has been `be_trigger_r` R in
     profit (e.g. 0.5R: for a short the candle's LOW reached entry - 0.5R). Then a later
     candle that CLOSES back above the entry price (below it, for a long) closes the
     trade. The exit is decided at that candle's close and filled at the next candle's
     open, as live would (it acts at the close and buys at market).
     - The arming touch and the closing-back can be the same candle: its low happened
       before its close, so by the close both are known.
     - be_trigger_r = 0 arms it from the entry: any close above the entry exits.
     - be_trigger_r at or above the target (rr) never fires: the target closes the trade
       first. So rr 1 + trigger 1 is exactly V2.
     - Stop and target are checked first, as in V1; the break-even exit only applies on a
       candle where neither was touched and it is not the close-out candle.

With breakeven_exit off (or be_trigger_r >= rr) and rr = 1 this is exactly V2 (checked
in tests/test_orb_matnifog_v3.py).

The 2R version, tested Dec 10, 2026 (184 saved 5m coins, zero cost, equal-money basket): V3 did NOT beat V2.
  - Research (start - Apr 20, 2026): V2 +6.40%/yr, Sharpe 0.50, worst drop -19 pts;
    2R alone +5.44%/yr, 0.34, -39; V3 +4.25%/yr, 0.28, -40.
  - The break-even exit cost money at every trigger vs 2R alone (0.5R +2.50, 1R +4.25,
    1.5R +5.14 %/yr); at 0R it halved the drop (-17) but also the return (+2.95).
  - 2R beat 1R in 2022-2025, lost in 2017-2021 and 2026.
  - Apr 21 - Oct 21, 2026 (already opened for V2): V2 +1.81%, V3 -1.07%.
    Oct 22 - Dec 04, 2026 (fresh, 6 weeks): V2 +4.47%, V3 +4.38%.

The 1R version (today's defaults), tested Dec 11, 2026 the same way: it does NOT beat V2
either. The break-even close cuts profit at every trigger; only trigger 0 rides smoother.
  - Research: V2 +6.40%/yr, Sharpe 0.50, worst -19; BE at 0.5R (default) +4.59, 0.41, -21;
    0R +3.26, 0.63, -12; 0.25R +4.53, 0.49, -11; 0.75R +5.61, 0.46, -23.
    (0R's better Sharpe is the best of 8 tries and was not checked on later months.)
  - Apr 21 - Oct 21, 2026: V2 +1.81%, 0.5R +0.01%. Oct 22 - Dec 04: V2 +4.47%, 0.5R +3.85%.

The V2 class is reached through its module (`_v2.OrbMatnifogV2`), never imported by name,
so the strategy registry's module scan does not see V2 a second time here.
"""
from __future__ import annotations

import dataclasses

import numpy as np

from services.strategies import orb_matnifog_v2 as _v2
from services.strategies.base import ParamSpec, ParamType


def _v3_schema() -> list:
    out = []
    for spec in _v2.OrbMatnifogV2.PARAM_SCHEMA:
        if spec.name == "rr":
            spec = dataclasses.replace(
                spec, default=1.0,
                description=("Target in R: this many times the risk (entry to stop), measured "
                             "from the real entry price. 1.0 = a 1:1 trade (as V2)."))
        out.append(spec)
        if spec.name == "rr":
            out.append(ParamSpec(
                "breakeven_exit", ParamType.BOOL, True, group="Exits",
                description=("Break-even close: once the trade has been in profit by the "
                             "amount below, a candle that CLOSES back above the entry price "
                             "(below it for a long) closes the trade at the next open.")))
            out.append(ParamSpec(
                "be_trigger_r", ParamType.FLOAT, 0.5, min=0.0, max=5.0, step=0.05,
                group="Exits",
                description=("How far in profit (in R) the trade must get before the "
                             "break-even close is armed. 0.5 = after price reached half "
                             "of 1R. 0 = armed from the entry: any close above entry exits. "
                             "Keep it below the target: at or above it, it never fires.")))
            out.append(ParamSpec(
                "be_arm_by", ParamType.SELECT, "bars", group="Exits",
                options=[{"value": "distance", "label": "Distance (R in profit)"},
                         {"value": "bars", "label": "Candles in the trade"}],
                description=("What switches the break-even on: price reaching be_trigger_r R "
                             "in profit, or be_after_bars candles passing in the trade.")))
            out.append(ParamSpec(
                "be_after_bars", ParamType.INT, 4, min=1, max=72, step=1, group="Exits",
                description=("With 'Candles in the trade': the break-even switches on after "
                             "this many candles (the fill candle counts as 1).")))
            out.append(ParamSpec(
                "be_style", ParamType.SELECT, "close", group="Exits",
                options=[{"value": "close", "label": "Exit on a close past entry"},
                         {"value": "stop", "label": "Move the stop to entry"}],
                description=("Close: a candle that closes back past the entry exits at the next "
                             "open. Stop: the stop itself moves to the entry (plus be_lock_r), "
                             "so a touch exits at that price from the next candle on.")))
            out.append(ParamSpec(
                "be_lock_r", ParamType.FLOAT, 0.0, min=-1.0, max=1.0, step=0.05, group="Exits",
                description=("With 'Move the stop': where the stop goes, in R from the entry. "
                             "0 = exactly the entry; +0.25 = locks a quarter R of profit; "
                             "-0.25 = gives the trade a quarter R of room. Never loosens the stop.")))
    return out


class OrbMatnifogV3(_v2.OrbMatnifogV2):
    PARAM_SCHEMA = _v3_schema()

    META = dataclasses.replace(
        _v2.OrbMatnifogV2.META,
        id="orb_matnifog_v3",
        name="ORB Matnifog V3",
        description=("ORB Matnifog, shorts only, 1R target: box = the first 30 min after "
                     "09:30 New York; sell short at the first 5m close below it; stop at the "
                     "box high; from the 4th candle in the trade, a close back above the entry "
                     "exits at break-even; flat at 16:00. One trade/day, no look-ahead."),
        schema=PARAM_SCHEMA,
        guide=(
            "Matnifog's opening-range breakout, shorts only, aiming for 1R. It marks the high "
            "and low of the first 30 minutes after 09:30 New York time (the 'box'), then "
            "trades the first break of that box once per weekday, only when the break is "
            "DOWN. Run it on 5m candles.\n\n"
            "- Sells short when: the first 5m candle after 10:00 to close outside the box "
            "closes BELOW it. Entry at the next candle's open.\n"
            "- No trade when: the first close outside the box is ABOVE it.\n"
            "- Stop loss: the box high.\n"
            "- Target: 1R - the same distance as entry to stop, from the real entry price.\n"
            "- Break-even close: from the 4th candle in the trade (20 minutes), a candle that "
            "closes back above the entry price closes the trade at the next open. It can also "
            "be switched on by distance (R in profit) instead, or turned off.\n"
            "- Optional: move the real stop to the entry instead of the close exit. Off.\n"
            "- Closes any open trade at 16:00 New York.\n\n"
            "If one candle touches both the stop and the target, the stop is assumed."
        ),
    )

    def _cfg(self):
        cfg = super()._cfg()
        if not hasattr(cfg, "be_on"):
            cfg.be_on = bool(self.p.get("breakeven_exit"))
            cfg.be_r = max(0.0, float(self.p.get("be_trigger_r", 1.0)))
            cfg.be_by_bars = self.p.get("be_arm_by") == "bars"
            cfg.be_bars = max(1, int(self.p.get("be_after_bars", 4)))
            cfg.be_stop = self.p.get("be_style") == "stop"
            cfg.be_lock = float(self.p.get("be_lock_r", 0.0))
        return cfg

    def _step(self, st: dict, ts: int, o: float, h: float, l: float, c: float,
              tod: int, wd: int, day: int):
        pos0 = st.get("pos", 0)
        fill_bar = pos0 != 0 and not st.get("filled")
        ev, stop_shown, tgt_shown, box = super()._step(st, ts, o, h, l, c, tod, wd, day)
        cfg = self._cfg()

        if ev is not None and ev[0] == "entry":
            st.update(entry_px=None, risk=None, be_armed=False, bars_in=0)
            return ev, stop_shown, tgt_shown, box
        # Only a trade that is still open after V1's stop / target / close-out checks.
        if pos0 == 0 or ev is not None or st.get("pos", 0) != pos0:
            return ev, stop_shown, tgt_shown, box
        if not cfg.be_on:
            return ev, stop_shown, tgt_shown, box

        if fill_bar:
            st["entry_px"] = o
            st["risk"] = (o - st["stop"]) if pos0 == 1 else (st["stop"] - o)
            st["bars_in"] = 0
        st["bars_in"] = st.get("bars_in", 0) + 1
        entry, risk = st.get("entry_px"), st.get("risk")
        side = "long" if pos0 == 1 else "short"

        if cfg.be_on and entry is not None and risk is not None and risk > 0:
            if cfg.be_by_bars:
                if st["bars_in"] >= cfg.be_bars:
                    st["be_armed"] = True
            elif pos0 == 1 and h >= entry + cfg.be_r * risk:
                st["be_armed"] = True
            elif pos0 == -1 and l <= entry - cfg.be_r * risk:
                st["be_armed"] = True
            if st.get("be_armed"):
                if cfg.be_stop:
                    # Move the real stop (only ever tighter); V1 checks it from the next
                    # candle on and fills at the level (or the open, if it gapped past).
                    lvl = entry + cfg.be_lock * risk if pos0 == 1 else entry - cfg.be_lock * risk
                    st["stop"] = max(st["stop"], lvl) if pos0 == 1 else min(st["stop"], lvl)
                elif (pos0 == 1 and c < entry) or (pos0 == -1 and c > entry):
                    ev = ("exit", side, "breakeven", np.nan)

        if ev is not None:
            st.update(pos=0, stop=None, target=None, filled=False,
                      entry_px=None, risk=None, be_armed=False, bars_in=0)
        return ev, stop_shown, tgt_shown, box

    def reset_position(self, state: dict) -> None:
        super().reset_position(state)
        state.update(entry_px=None, risk=None, be_armed=False, bars_in=0)
