"""
Regime Coach — the AI chat beside the Regime Studio (Market Lab, Part 4).

A Claude (claude-opus-5-5) conversation that helps tune a trend detector the honest
way. Its instructions are the markdown files in backend/skills/regime-coach/, read on
every message, plus the detector slider list from trend_regimes.METHODS.

Every tool is read-only and works on TUNE-PERIOD CANDLES ONLY: `_tune_df` cuts the
coin's data at the "Check starts" date before any tool sees it, so the check period
and the holdout can't reach the model, whatever it asks for.

  score_settings  one setting: color score, trades vs holding, does it predict
  sweep_setting   one knob over several values (plateau check)
  coin_flip       real coin vs 20 shuffled copies
  scorecard       one setting on several coins x timeframes
  propose_settings  an Apply card in the chat (moves the user's sliders when clicked)

Same conversation rules as the Strategy Builder (services/strategy_builder.py): the
message array lives in the browser, is re-sent each turn, and is append-only with
thinking blocks replayed verbatim, so `system` and the tools never vary between
requests. What the user is looking at rides in each user turn as a bracket line.

SSE events: token {text} · tool_ran {name, summary, tried[]} · proposal {method,
knobs, reason} · state {messages} · done {} · error {message}
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Iterator

import numpy as np

from config import SKILLS_DIR
from services import ai_insights
from services import regime_studio as rs
from services.strategies import trend_regimes as tr
from services.strategy_builder import _friendly_error, _result_block, _sse, serialize_blocks

log = logging.getLogger(__name__)

_MODEL = "claude-opus-5-5"
_EFFORT = "medium"        # Opus 5.5's default, set explicitly
_MAX_TOKENS = 32000
_MAX_TURNS = 12           # backstop against a runaway tool loop
_BETAS = [
    "server-side-fallback-2026-07-01",      # retry a safety-classifier refusal on another model
    "thinking-binding-controls-2026-08-01",  # lets us set drop_block below
]
RULES_DIR = os.path.join(SKILLS_DIR, "regime-coach")
MAX_SWEEP = 15
MAX_COINS = 12
MAX_CELLS = 24
TIMEFRAMES = ("15m", "1h", "4h")
RUNS = rs.FAKE_RUNS


# ---------------------------------------------------------------------------
# System prompt (byte-identical across a conversation)
# ---------------------------------------------------------------------------
def rules_files() -> list[str]:
    return sorted(f for f in os.listdir(RULES_DIR)
                  if f.lower().endswith(".md") and f.lower() != "readme.md")


def _catalog_text() -> str:
    lines = ["# Detector sliders (method -> knobs)"]
    for mid, m in tr.METHODS.items():
        lines.append(f"\n## `{mid}`: {m['label']}\n{m['summary']}")
        for k in m["knobs"]:
            lines.append(f"- `{k['key']}` ({k['label']}): default {k['default']}, range {k['min']} to "
                         f"{k['max']}, step {k['step']}. {k['help']}")
    return "\n".join(lines)


def system_text() -> str:
    parts = []
    for fname in rules_files():
        with open(os.path.join(RULES_DIR, fname), "r", encoding="utf-8") as f:
            parts.append(f"<!-- {fname} -->\n" + f.read().strip())
    parts.append(_catalog_text())
    return "\n\n".join(parts)


def _system() -> list:
    return [{"type": "text", "text": system_text(), "cache_control": {"type": "ephemeral"}}]


# ---------------------------------------------------------------------------
# Tools (fixed for the whole conversation)
# ---------------------------------------------------------------------------
_SETTING = {
    "method": {"type": "string", "enum": list(tr.METHODS), "description": "Detector method."},
    "knobs": {"type": "object", "description": "Slider values for that method, e.g. "
              "{\"entry_lookback\": 20, \"exit_lookback\": 10}. Missing sliders use their defaults."},
}
_WHERE = {
    "symbol": {"type": "string", "description": "Coin, e.g. ETHUSDT. Default: the user's chart."},
    "timeframe": {"type": "string", "enum": list(TIMEFRAMES), "description": "Default: the user's chart."},
}


def _tool(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"name": name, "description": description, "eager_input_streaming": True,
            "input_schema": {"type": "object", "properties": props, "required": required,
                             "additionalProperties": False}}


TOOLS = [
    _tool("score_settings",
          "Score one detector setting on the Tune period: description score vs the answer key, "
          "trades (both / longs / shorts, before costs) vs holding the coin, and does-it-predict.",
          {**_SETTING, **_WHERE}, ["method"]),
    _tool("sweep_setting",
          "Score one knob over 2-15 values with the other knobs fixed (Tune period). Use it to check "
          "for a plateau (nearby values score about the same) before recommending a value.",
          {**_SETTING, "knob": {"type": "string", "description": "Which slider to vary."},
           "values": {"type": "array", "items": {"type": "number"}, "description": "2-15 values to try."},
           **_WHERE}, ["method", "knob", "values"]),
    _tool("coin_flip",
          "Real coin vs 20 shuffled copies of its Tune candles (trends destroyed, each candle and "
          "the overall drift kept). Says whether the trades beat luck.",
          {**_SETTING, **_WHERE}, ["method"]),
    _tool("scorecard",
          "One setting on several coins and timeframes (Tune period), each cell real vs 20 shuffles. "
          f"At most {MAX_COINS} coins and {MAX_CELLS} cells.",
          {**_SETTING,
           "symbols": {"type": "array", "items": {"type": "string"}, "description": "Coins, e.g. [\"BTCUSDT\"]."},
           "timeframes": {"type": "array", "items": {"type": "string", "enum": list(TIMEFRAMES)}}},
          ["method", "symbols", "timeframes"]),
    _tool("propose_settings",
          "Show the user an Apply card with this setting. Clicking Apply moves their sliders. "
          "At most one per reply, only for a setting you have scored and sweep-checked.",
          {**_SETTING, "reason": {"type": "string", "description": "One or two plain sentences, with the numbers."}},
          ["method", "knobs", "reason"]),
]


# ---------------------------------------------------------------------------
# Tool execution — Tune-period candles only
# ---------------------------------------------------------------------------
def _d(t: int) -> str:
    return datetime.fromtimestamp(int(t), tz=timezone.utc).strftime("%b %d, %Y")


def _r(x):
    """Round floats to 2 decimals (fewer tokens, same meaning)."""
    if isinstance(x, float):
        return None if not np.isfinite(x) else round(x, 2)
    if isinstance(x, dict):
        return {k: _r(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_r(v) for v in x]
    return x


def _setting(ti: dict) -> tuple[str, dict]:
    """Validate method + knobs (tool inputs stream unvalidated, so check them here)."""
    method = ti.get("method")
    if method not in tr.METHODS:
        raise ValueError(f"method must be one of: {', '.join(tr.METHODS)}.")
    knobs = ti.get("knobs") or {}
    if not isinstance(knobs, dict):
        raise ValueError("knobs must be an object of slider values.")
    allowed = {k["key"] for k in tr.METHODS[method]["knobs"]}
    unknown = sorted(set(knobs) - allowed)
    if unknown:
        raise ValueError(f"{method} has no slider {', '.join(unknown)}. Its sliders: {', '.join(sorted(allowed))}.")
    for k, v in knobs.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"slider {k} must be a number.")
    return method, tr.method_params(method, knobs)


def _key(method: str, knobs: dict) -> str:
    return json.dumps([method, knobs], sort_keys=True)


def _where(ti: dict, ctx: dict) -> tuple[str, str]:
    sym = str(ti.get("symbol") or ctx["symbol"]).strip().upper()
    tf = str(ti.get("timeframe") or ctx["timeframe"]).strip()
    return sym, tf


def _tune_df(sym: str, tf: str, ctx: dict):
    """The coin's candles BEFORE the check period — the only data any tool reads."""
    cache = ctx.setdefault("_dfs", {})
    if (sym, tf) not in cache:
        df, _ = rs._load(sym, tf)
        cache[(sym, tf)] = df[df["time"] < ctx["check_start"]].reset_index(drop=True)
    df = cache[(sym, tf)]
    if len(df) < tr.VOL_WINDOW * 3:
        raise ValueError(f"{sym} {tf} has only {len(df)} candles before the check period.")
    return df


def _compact_eval(sym: str, tf: str, method: str, ev: dict) -> dict:
    s = ev["scores"]
    out = {"coin": sym, "timeframe": tf, "method": method, "knobs": ev["knobs"],
           "tune_dates": f"{_d(ev['start_time'])} - {_d(ev['end_time'])}", "candles": ev["candles"]}
    if s.get("too_few"):
        out["description_score"] = "too few candles to score"
    else:
        t = s["trends"]["all"]
        out["description_score"] = {
            "beats_lazy_guess_pts": s["gain_pts"], "agreement_pct": s["agreement_pct"],
            "lazy_guess_pct": s["lazy_pct"], "trends_caught_pct": t["caught_pct"],
            "median_lag_candles": t["median_lag_bars"], "median_lag_hours": t["median_lag_hours"],
            "color_changes_per_day": s["flips_per_day"], "time_in_color_pct": s["detector_share"]}
    out["trades_before_costs"] = ev["trades"]
    out["hold_pct"] = ev["hold_pct"]
    p = ev.get("predict")
    if p and not p.get("too_few"):
        out["does_it_predict"] = {
            "candles_ahead": rs.DEFAULT_FWD, "after_any_candle_avg_pct": p["all"]["avg_pct"],
            **{c: {"avg_pct": p[c]["avg_pct"], "gap_pct": p[c]["edge_pct"], "noise": p[c]["noise"]}
               for c in ("up", "side", "down")}}
    return _r(out)


def _luck(beats: int, runs: int) -> float:
    return 100.0 * (runs - beats + 1) / (runs + 1)


def _flip_line(s: dict | None) -> dict | None:
    if not s:
        return None
    return {**s, "chance_by_luck_pct": _luck(s["real_beats"], s["runs"])}


def _execute_tool(name: str, ti: dict, ctx: dict):
    """Run one tool -> (content_str, is_error, events)."""
    ti = ti or {}
    try:
        if name == "score_settings":
            method, knobs = _setting(ti)
            sym, tf = _where(ti, ctx)
            ev = rs.tune_eval(_tune_df(sym, tf, ctx), method, knobs, ctx["answer"])
            out = _compact_eval(sym, tf, method, ev)
            return json.dumps(out), False, [("tool_ran", {
                "name": name, "summary": f"Scored {method} on {sym} {tf} (Tune)", "tried": [_key(method, knobs)]})]

        if name == "sweep_setting":
            method, knobs = _setting(ti)
            knob = ti.get("knob")
            spec = next((k for k in tr.METHODS[method]["knobs"] if k["key"] == knob), None)
            if spec is None:
                raise ValueError(f"{method} has no slider {knob}.")
            values = ti.get("values")
            if (not isinstance(values, list) or not 2 <= len(values) <= MAX_SWEEP
                    or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values)):
                raise ValueError(f"values must be a list of 2-{MAX_SWEEP} numbers.")
            sym, tf = _where(ti, ctx)
            df = _tune_df(sym, tf, ctx)
            rows, tried, hold = [], [], None
            for v in values:
                k = tr.method_params(method, {**knobs, knob: v})
                ev = rs.tune_eval(df, method, k, ctx["answer"], with_predict=False)
                s, hold = ev["scores"], ev["hold_pct"]
                t = (s.get("trends") or {}).get("all") or {}
                rows.append({"value": k[knob], "beats_lazy_guess_pts": s.get("gain_pts"),
                             "trends_caught_pct": t.get("caught_pct"), "median_lag_candles": t.get("median_lag_bars"),
                             "color_changes_per_day": s.get("flips_per_day"), "trades_before_costs": ev["trades"]})
                tried.append(_key(method, k))
            out = _r({"coin": sym, "timeframe": tf, "method": method, "fixed_knobs": knobs, "knob": knob,
                      "hold_pct": hold, "rows": rows})
            return json.dumps(out), False, [("tool_ran", {
                "name": name, "summary": f"Swept {knob} over {len(values)} values on {sym} {tf} (Tune)", "tried": tried})]

        if name == "coin_flip":
            method, knobs = _setting(ti)
            sym, tf = _where(ti, ctx)
            df = _tune_df(sym, tf, ctx)
            res = rs.flip_frame(df, 0, len(df), method, knobs, ctx["answer"], RUNS)
            out = _r({"coin": sym, "timeframe": tf, "method": method, "knobs": knobs,
                      "tune_dates": f"{_d(res['start_time'])} - {_d(res['end_time'])}",
                      "trade_sums": {v: _flip_line(res["trades"][v]) for v in ("both", "long", "short")},
                      "time_in_trend_color": _flip_line(res["trend_share"]),
                      "beats_lazy_guess": _flip_line(res["gain_pts"]),
                      "real_trade_counts": res["real_trade_counts"]})
            return json.dumps(out), False, [("tool_ran", {
                "name": name, "summary": f"Coin-flip test on {sym} {tf} (Tune)", "tried": [_key(method, knobs)]})]

        if name == "scorecard":
            method, knobs = _setting(ti)
            syms = ti.get("symbols")
            tfs = ti.get("timeframes")
            if not isinstance(syms, list) or not 1 <= len(syms) <= MAX_COINS:
                raise ValueError(f"symbols must be a list of 1-{MAX_COINS} coins.")
            if not isinstance(tfs, list) or not tfs or any(t not in TIMEFRAMES for t in tfs):
                raise ValueError(f"timeframes must be a list drawn from {', '.join(TIMEFRAMES)}.")
            cells = [(str(s).strip().upper(), t) for s in syms for t in dict.fromkeys(tfs)]
            if len(cells) > MAX_CELLS:
                raise ValueError(f"{len(cells)} cells; the most is {MAX_CELLS}.")
            rows, luck = [], {"both": 0, "long": 0, "short": 0}
            n_ok = 0
            for sym, tf in cells:
                try:
                    df = _tune_df(sym, tf, ctx)
                except (FileNotFoundError, ValueError) as e:
                    rows.append({"coin": sym, "timeframe": tf, "error": str(e)})
                    continue
                p = rs._period_vs_fakes(df, 0, len(df), method, knobs, RUNS)
                if p.get("too_few"):
                    rows.append({"coin": sym, "timeframe": tf, "error": "too few candles"})
                    continue
                n_ok += 1
                row = {"coin": sym, "timeframe": tf, "hold_pct": p["hold_pct"]}
                for v in ("both", "long", "short"):
                    c = p[v]
                    lp = _luck(c["beats"], c["runs"])
                    luck[v] += lp <= 5
                    row[v] = {"n": c["n"], "sum_pct": c["sum_pct"], "growth_pct": c["growth_pct"],
                              "beats": c["beats"], "chance_by_luck_pct": lp}
                rows.append(row)
            out = _r({"method": method, "knobs": knobs, "runs_per_cell": RUNS, "cells": rows,
                      "summary": {"cells_scored": n_ok, "beat_all_shuffles": luck,
                                  "expected_by_luck_alone": n_ok / (RUNS + 1)}})
            return json.dumps(out), False, [("tool_ran", {
                "name": name, "summary": f"Scorecard: {n_ok} cells (Tune)", "tried": [_key(method, knobs)]})]

        if name == "propose_settings":
            method, knobs = _setting(ti)
            reason = str(ti.get("reason") or "").strip()
            return ("Shown to the user as an Apply card. Applying only moves their sliders; they decide.",
                    False, [("proposal", {"method": method, "knobs": knobs, "reason": reason})])

        return f"ERROR: unknown tool '{name}'.", True, []
    except (ValueError, FileNotFoundError) as e:
        return f"ERROR: {e}", True, []
    except Exception as e:
        log.exception("regime coach tool %s failed", name)
        return f"ERROR: {type(e).__name__}: {e}", True, []


# ---------------------------------------------------------------------------
# SSE streaming loop
# ---------------------------------------------------------------------------
def _stream_turn(client, messages):
    with client.beta.messages.stream(
        model=_MODEL, max_tokens=_MAX_TOKENS,
        system=_system(), tools=TOOLS, messages=messages,
        thinking={"type": "adaptive",
                  "block_binding": {"prefix_mismatch_behavior": "drop_block"}},
        output_config={"effort": _EFFORT},
        cache_control={"type": "ephemeral"},
        betas=_BETAS,
        extra_body={"fallbacks": "default"},
    ) as stream:
        for text in stream.text_stream:
            yield _sse("token", {"text": text})
        final = stream.get_final_message()
    return serialize_blocks(final.content), final


def _context(body: dict) -> dict:
    method = body.get("method") or tr.DEFAULT_METHOD
    if method not in tr.METHODS:
        method = tr.DEFAULT_METHOD
    return {
        "symbol": str(body.get("symbol") or "BTCUSDT").upper(),
        "timeframe": str(body.get("timeframe") or "1h"),
        "method": method,
        "knobs": tr.method_params(method, body.get("knobs") or {}),
        "answer": rs._answer_params(body.get("answer")),
        "check_start": int(body.get("check_start") or rs.DEFAULT_CHECK_START),
        "trials": int(body.get("trials") or 0),
    }


def _user_turn(text: str, ctx: dict) -> dict:
    # What the user is looking at lives in the (append-only) user turn, never in `system`.
    knobs = json.dumps(ctx["knobs"], separators=(", ", ": "))
    a = ctx["answer"]
    head = (f"[Studio: {ctx['symbol']} {ctx['timeframe']} · on screen: {ctx['method']} {knobs} · "
            f"answer key: swing {a['swing']:g}, trend {a['trend']:g} · Tune: before {_d(ctx['check_start'])} · "
            f"settings tried so far: {ctx['trials']}]")
    return {"role": "user", "content": f"{head}\n{text}"}


def stream_chat(body: dict) -> Iterator[str]:
    """Main entry — a generator of SSE strings for the route to stream."""
    try:
        client = ai_insights._client()
    except ai_insights.AIDisabledError as e:
        yield _sse("error", {"message": str(e)})
        return

    ctx = _context(body)
    messages = list(body.get("messages") or [])
    text = (body.get("user_input") or "").strip()
    if not text:
        yield _sse("error", {"message": "Type a message first."})
        return
    messages.append(_user_turn(text, ctx))

    try:
        for _ in range(_MAX_TURNS):
            try:
                assistant_blocks, final = yield from _stream_turn(client, messages)
            except ValueError as e:
                # A streamed tool call whose input isn't valid JSON (eager input streaming).
                log.warning("regime coach: unreadable tool input: %s", e)
                yield _sse("error", {"message": "The coach sent a broken tool call. Ask again."})
                yield _sse("state", {"messages": messages})
                yield _sse("done", {})
                return

            if final.stop_reason == "refusal":
                cat = getattr(getattr(final, "stop_details", None), "category", None)
                yield _sse("error", {"message": "Claude declined this request"
                                     + (f" ({cat})" if cat else "") + ". Try rephrasing it."})
                yield _sse("state", {"messages": messages})
                yield _sse("done", {})
                return

            if final.stop_reason == "max_tokens":
                messages.append({"role": "assistant",
                                 "content": [b for b in assistant_blocks if b.get("type") != "tool_use"]
                                 or [{"type": "text", "text": "(cut off)"}]})
                yield _sse("error", {"message": "The reply was cut off (too long). Ask it to continue."})
                yield _sse("state", {"messages": messages})
                yield _sse("done", {})
                return

            messages.append({"role": "assistant", "content": assistant_blocks})
            tool_uses = [b for b in assistant_blocks if b.get("type") == "tool_use"]
            if not tool_uses:
                yield _sse("state", {"messages": messages})
                yield _sse("done", {})
                return

            results = []
            for b in tool_uses:
                content, is_err, events = _execute_tool(b["name"], b.get("input") or {}, ctx)
                for ev in events:
                    yield _sse(*ev)
                results.append(_result_block(b["id"], content, is_err))
            messages.append({"role": "user", "content": results})

        yield _sse("state", {"messages": messages})
        yield _sse("done", {"capped": True})
    except Exception as e:
        log.exception("regime coach stream failed")
        yield _sse("error", {"message": _friendly_error(e)})
