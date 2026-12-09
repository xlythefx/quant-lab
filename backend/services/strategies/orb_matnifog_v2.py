"""
ORB Matnifog V2 - ORB Matnifog V1 with longs switched off: shorts only (Dec 09, 2026).

Everything else is V1 unchanged (box 09:30-10:00 New York, the first 5m close outside the
box decides the day, stop = other side of the box, 1R target, flat at 16:00, one trade per
day). Only the `sides` default changes, from long + short to short only.

Why: on all 184 saved 5m coins (research to Apr 20, 2026, zero cost) the shorts carried V1
and the longs made about nothing (short-only basket +6.40%/yr, long-only +0.43%/yr). The
sealed Apr 21 - Oct 21, 2026 holdout was opened once for short only on Dec 09, 2026 and
passed, but weakly (+1.89%, t 0.38). See the `orb-matnifog-2026` entry in holdouts.py.

A side that is off still lets the first break lock the day: an up-break day is a no-trade
day here, exactly as V1 with sides = {long: off, short: on}. So V2 with defaults decides on
the same bars as that V1 setting (checked in tests/test_orb_matnifog_v2.py).

The V1 class is reached through its module (`_v1.OrbMatnifogV1`), never imported by name,
so the strategy registry's module scan does not see V1 a second time here.
"""
from __future__ import annotations

import dataclasses

from services.strategies import orb_matnifog_v1 as _v1

_SHORT_ONLY = {"long": False, "short": True}


def _v2_schema() -> list:
    out = []
    for spec in _v1.OrbMatnifogV1.PARAM_SCHEMA:
        if spec.name == "sides":
            spec = dataclasses.replace(
                spec, default=dict(_SHORT_ONLY),
                description=("V2 trades shorts only by default (breaks below the box). Long "
                             "can be switched back on, which makes it V1. The first break "
                             "decides the day, so an up-break day is a no-trade day."))
        out.append(spec)
    return out


class OrbMatnifogV2(_v1.OrbMatnifogV1):
    PARAM_SCHEMA = _v2_schema()

    META = dataclasses.replace(
        _v1.OrbMatnifogV1.META,
        id="orb_matnifog_v2",
        name="ORB Matnifog V2",
        description=("ORB Matnifog V1, shorts only: box = the first 30 min after 09:30 New "
                     "York; sell short at the first 5m close below it (an up-break day is "
                     "skipped); stop at the box high, 1:1 target, flat at 16:00. One "
                     "trade/day, no look-ahead."),
        schema=PARAM_SCHEMA,
        guide=(
            "Matnifog's opening-range breakout, shorts only. It marks the high and low of the "
            "first 30 minutes after 09:30 New York time (the 'box'), then trades the first "
            "break of that box once per weekday, but only when the break is DOWN. Run it on "
            "5m candles.\n\n"
            "- Sells short when: the first 5m candle after 10:00 to close outside the box "
            "closes BELOW it. Entry at the next candle's open.\n"
            "- No trade when: the first close outside the box is ABOVE it (that break still "
            "decides the day).\n"
            "- Stop loss: the box high.\n"
            "- Target: 1R - the same distance as entry to stop, the other way, from the real "
            "entry price. If one candle touches both, the stop is assumed.\n"
            "- Closes any open trade at 16:00 New York.\n\n"
            "Why shorts only: on 184 coins V1's shorts made the money and its longs made about "
            "nothing. The untouched Apr-Oct 2026 test passed, but only weakly, so treat it as "
            "a demo-trading candidate, not a proven strategy."
        ),
    )
