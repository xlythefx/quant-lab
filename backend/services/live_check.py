"""
Live check: does a strategy's LIVE part (on_candle) trade on the same candles as
its BACKTEST part (vectorized)?

QuantLab keeps two copies of every strategy: vectorized() for back-tests and
on_candle() for live trading (the alerts daemon calls it once per closed candle
and turns each Signal into a BUY / SELL / EXIT_LONG / EXIT_SHORT webhook). If the
two disagree, the live account trades something the backtest never tested.

This replays on_candle candle by candle over a slice of saved data and compares
the ordered actions on every candle with the backtest's. Halfway through it
simulates a server restart: the state goes through JSON exactly as the daemon
saves it (alerts_daemon._json_safe) and a fresh strategy object carries on.

The backtest side is read the way the engine reads it: entry/exit columns
(cond_*/bar_exit_* preferred, as in portfolio_runner), walked one position at a
time with exits before entries on each candle.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from services import live_alerter, market_data, strategy_registry

DEFAULT_BARS = 2000
MAX_DIFFS = 10


def _fmt(t: int) -> str:
    return datetime.fromtimestamp(int(t), tz=timezone.utc).strftime("%b %d, %Y %H:%M UTC")


def _action(side: str, kind: str) -> str:
    return live_alerter._ACTION_MAP.get((side, kind), f"{side}/{kind}")


def _col(out: pd.DataFrame, preferred: str, fallback: str, n: int) -> np.ndarray:
    name = preferred if preferred in out.columns else fallback
    if name not in out.columns:
        return np.zeros(n, dtype=bool)
    return out[name].fillna(False).to_numpy(dtype=bool)


def backtest_actions(strategy_cls, params: dict, df: pd.DataFrame) -> dict[int, list[str]]:
    """{candle index: [actions in order]} from vectorized(), one position at a time."""
    out = strategy_cls(params).vectorized(df.copy())
    n = len(out)
    el, es = _col(out, "cond_long", "entry_long", n), _col(out, "cond_short", "entry_short", n)
    xl, xs = _col(out, "bar_exit_long", "exit_long", n), _col(out, "bar_exit_short", "exit_short", n)
    acts: dict[int, list[str]] = {}
    pos = 0
    for i in range(n):
        a = []
        if pos == 1 and xl[i]:
            a.append("EXIT_LONG"); pos = 0
        elif pos == -1 and xs[i]:
            a.append("EXIT_SHORT"); pos = 0
        if pos == 0:
            if el[i]:
                a.append("BUY"); pos = 1
            elif es[i]:
                a.append("SELL"); pos = -1
        if a:
            acts[i] = a
    return acts


def _as_list(out) -> list:
    return [] if out is None else (out if isinstance(out, list) else [out])


def live_actions(strategy_cls, params: dict, df: pd.DataFrame, warmup: int = 0,
                 restart_at: int | None = None) -> dict[int, list[str]]:
    """{candle index: [actions in order]} from on_candle(), replayed the way the
    alerts daemon runs it: the first `warmup` candles warm the indicators and
    their actions are discarded, then reset_position() forces it flat (a fresh
    start never believes in a trade the bot didn't get). Before candle
    `restart_at` a restart is simulated: state -> JSON -> a fresh strategy object."""
    from services.alerts_daemon import _json_safe   # the daemon's own save format

    strat, state = strategy_cls(params), {}
    acts: dict[int, list[str]] = {}
    rows = df[["time", "open", "high", "low", "close", "volume"]].to_numpy()
    for i, (t, o, h, l, c, v) in enumerate(rows):
        if warmup and i == warmup:
            strat.reset_position(state)
        if restart_at is not None and i == restart_at:
            try:
                state = json.loads(json.dumps(_json_safe(state)))
            except (TypeError, ValueError) as e:
                raise LiveCheckError(f"the live state can't be saved as JSON ({e}); a server restart "
                                     f"would lose it. Store only numbers, strings, lists and dicts.")
            strat = strategy_cls(params)
        candle = {"time": int(t), "open": float(o), "high": float(h), "low": float(l),
                  "close": float(c), "volume": float(v), "isClosed": True}
        try:
            sigs = _as_list(strat.on_candle(candle, state))
        except Exception as e:
            raise LiveCheckError(f"on_candle raised on the candle at {_fmt(t)}: "
                                 f"{type(e).__name__}: {e}")
        a = [_action(s.side, s.kind) for s in sigs]
        if a and i >= warmup:
            acts[i] = a
    return acts


class LiveCheckError(RuntimeError):
    """The live part crashed or can't survive a restart: not live-ready."""


def _positions(acts: dict[int, list[str]], n: int) -> tuple[np.ndarray, np.ndarray]:
    """Position (0/1/-1) and the candle it was opened on, at the START of each candle."""
    pos_a, ent_a = np.zeros(n, dtype=int), np.full(n, -1)
    pos, ent = 0, -1
    for i in range(n):
        pos_a[i], ent_a[i] = pos, ent
        for a in acts.get(i, []):
            if a in ("EXIT_LONG", "EXIT_SHORT"):
                pos, ent = 0, -1
            elif a in ("BUY", "SELL"):
                pos, ent = (1 if a == "BUY" else -1), i
    return pos_a, ent_a


def check(strategy_cls, df: pd.DataFrame, params: dict | None = None,
          warmup: int | None = None) -> dict:
    """Compare backtest vs live actions candle by candle.

    The first `warmup` candles (default: the strategy's warmup_bars(), at most a
    third of `df`) only warm the live part up, as the daemon does on a fresh
    start. Comparing starts at the first candle after that where both sides hold
    the same position opened on the same candle (usually: both flat) — before
    that, a difference is just the forced-flat fresh start, which live has too."""
    params = dict(params or {})
    note = ""
    if any(s.name == "pyramiding" for s in strategy_cls.PARAM_SCHEMA):
        params["pyramiding"] = 1
        note = "Checked with one position at a time (pyramiding 1)."
    df = df.reset_index(drop=True)
    n = len(df)
    times = df["time"].to_numpy(np.int64)
    if warmup is None:
        warmup = min(int(strategy_cls(params).warmup_bars()), n // 3)
    warmup = max(0, min(int(warmup), n - 1))
    restart_at = warmup + (n - warmup) // 2

    want = backtest_actions(strategy_cls, params, df)
    try:
        got = live_actions(strategy_cls, params, df, warmup=warmup, restart_at=restart_at)
    except LiveCheckError as e:
        return {"bars": n - warmup, "from": _fmt(times[warmup]), "to": _fmt(times[-1]),
                "warmup_bars": warmup, "note": note, "live_ready": False,
                "verdict": "NOT LIVE-READY", "error": str(e),
                "backtest_actions": None, "live_actions": None, "matching": 0, "differences": []}

    bt_pos, bt_ent = _positions(want, n)
    lv_pos, lv_ent = _positions(got, n)
    synced = np.nonzero((bt_pos == lv_pos) & (bt_ent == lv_ent) & (np.arange(n) >= warmup))[0]
    start = int(synced[0]) if len(synced) else n
    if start >= n:
        note = (note + " The backtest and the live part never held the same position after the "
                       "warm-up, so the whole window counts as different.").strip()
        start = warmup
    want = {i: a for i, a in want.items() if i >= start}
    got = {i: a for i, a in got.items() if i >= start}

    n_want = sum(len(a) for a in want.values())
    n_got = sum(len(a) for a in got.values())
    matching = sum((Counter((i, x) for i, a in want.items() for x in a)
                    & Counter((i, x) for i, a in got.items() for x in a)).values())
    bad = sorted(i for i in set(want) | set(got) if want.get(i) != got.get(i))
    diffs = [{"time": _fmt(times[i]), "backtest": " then ".join(want.get(i, [])) or "nothing",
              "live": " then ".join(got.get(i, [])) or "nothing"} for i in bad[:MAX_DIFFS]]

    if bad:
        verdict, ready = "NOT LIVE-READY", False
    elif n_want == 0:
        verdict, ready = "UNPROVEN (no trades in the check window)", False
    else:
        verdict, ready = "LIVE-READY", True
    return {"bars": n - start, "from": _fmt(times[min(start, n - 1)]), "to": _fmt(times[-1]),
            "warmup_bars": warmup, "restart_checked": start < restart_at, "note": note,
            "live_ready": ready, "verdict": verdict, "backtest_actions": n_want,
            "live_actions": n_got, "matching": matching, "candles_that_differ": len(bad),
            "differences": diffs}


def check_strategy(strategy_id: str, symbol: str, timeframe: str,
                   params: dict | None = None, bars: int = DEFAULT_BARS) -> dict:
    """Live check on the last `bars` saved candles of symbol/timeframe (plus the
    strategy's warm-up candles before them)."""
    cls = strategy_registry.get_strategy_class(strategy_id)   # KeyError if unknown
    broker = market_data.broker_for(symbol, timeframe)
    if broker is None:
        raise LiveCheckError(f"no saved data for {symbol} {timeframe}.")
    df = market_data.load_parquet(symbol, timeframe, broker)
    bars = max(300, min(int(bars or DEFAULT_BARS), 20000))
    p = dict(params or {})
    if any(s.name == "pyramiding" for s in cls.PARAM_SCHEMA):
        p["pyramiding"] = 1
    warmup = min(int(cls(p).warmup_bars()), 5000)
    res = check(cls, df.tail(bars + warmup), params, warmup=min(warmup, max(0, len(df) - bars)))
    return {"strategy_id": strategy_id, "symbol": symbol, "timeframe": timeframe, **res}


def summary_line(res: dict) -> str:
    """One plain line for the chat / approval result."""
    where = f"{res.get('symbol', '')} {res.get('timeframe', '')}".strip()
    span = f"{res['bars']:,} {where} candles ({res['from']} – {res['to']})"
    if res.get("error"):
        return f"Live check: NOT LIVE-READY. {res['error']}"
    if res["live_ready"]:
        restart = ", including after a simulated restart" if res.get("restart_checked") else ""
        return (f"Live check: LIVE-READY. All {res['backtest_actions']:,} backtest actions were "
                f"sent by the live part on the same candles over {span}{restart}.")
    if res["backtest_actions"] == 0 and not res["differences"]:
        return f"Live check: UNPROVEN. No trades over {span}, so nothing could be compared."
    return (f"Live check: NOT LIVE-READY. {res['candles_that_differ']:,} candle(s) differ over "
            f"{span}: backtest {res['backtest_actions']:,} actions, live {res['live_actions']:,}.")
