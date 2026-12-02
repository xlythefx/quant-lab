"""
AI Strategy Builder — the streaming, tool-using chat behind the Strategy Sandbox.

The model's instructions are the markdown files in backend/skills/strategy-builder/
(how to behave, the strategy-file contract, the four live actions BUY / SELL /
EXIT_LONG / EXIT_SHORT, a reference template, and the Pine Script rules). They are
read on every request, so editing a file changes the chat without a code change.

A single Claude (claude-opus-5-5) conversation that can:
  - list_strategies / read_strategy / run_backtest /
    check_live_parity                                 (SAFE — run automatically)
  - create_strategy / edit_strategy /
    archive_strategy / delete_strategy                (MUTATING — user must approve)

Every create/edit is followed by a load-and-backtest smoke test and the LIVE CHECK
(services/live_check.py): on_candle replayed candle by candle must send the same
actions on the same candles as vectorized(), across a simulated restart.

The whole conversation lives in the browser and is re-sent each turn. It is kept
APPEND-ONLY and replayed verbatim (thinking blocks included): Opus 5.5's thinking
blocks are bound to the exact conversation that produced them, so the system
prompt and tools never vary between requests — the chart the user is looking at
rides in each user message as a "[Chart: SYMBOL TF]" line instead. If the rules
files are edited mid-conversation, `drop_block` drops the stale thinking instead
of failing the request.

SSE events emitted (each: "event: <name>\\ndata: <json>\\n\\n"):
  token            {text}                  streaming assistant text
  tool_ran         {name, summary}         a safe tool finished (UI chip)
  backtest_result  {result}                full backtest payload for the chart
  strategies_changed {}                    a file changed — refresh strategy lists
  proposal         {tool_use_id, name, input}   mutating tool awaiting approval
  state            {messages}              updated opaque message array to persist
  done             {awaiting_approval?}    turn finished
  error            {message}
"""
from __future__ import annotations

import json
import logging
import os
from typing import Iterator

from config import SKILLS_DIR
from services import (ai_insights, live_check, market_data, portfolio_runner,
                      strategy_files, strategy_registry)
from services.portfolio_runner import StrategySpec

log = logging.getLogger(__name__)

_MODEL = "claude-opus-5-5"
_EFFORT = "medium"        # Opus 5.5's own default; raise to "high" if code quality slips
_MAX_TOKENS = 32000       # thinking counts toward this, and create/edit carry a whole file
_MAX_TURNS = 10           # backstop against a runaway tool loop
_READ_CAP = 24000         # truncate read_strategy source fed to the model
_BETAS = [
    "server-side-fallback-2026-07-01",      # retry a safety-classifier refusal on another model
    "thinking-binding-controls-2026-08-01",  # lets us set drop_block below
]
RULES_DIR = os.path.join(SKILLS_DIR, "strategy-builder")

SAFE_TOOLS = {"list_strategies", "read_strategy", "run_backtest", "check_live_parity"}
MUTATING_TOOLS = {"create_strategy", "edit_strategy", "archive_strategy", "delete_strategy"}


# ---------------------------------------------------------------------------
# System prompt = the rules files, in file-name order (README.md is for people)
# ---------------------------------------------------------------------------

def rules_files() -> list[str]:
    return sorted(f for f in os.listdir(RULES_DIR)
                  if f.lower().endswith(".md") and f.lower() != "readme.md")


def rules_text() -> str:
    parts = []
    for fname in rules_files():
        with open(os.path.join(RULES_DIR, fname), "r", encoding="utf-8") as f:
            parts.append(f"<!-- {fname} -->\n" + f.read().strip())
    return "\n\n".join(parts)


def _system() -> list:
    # Must be byte-identical across a conversation (see module docstring).
    return [{"type": "text", "text": rules_text(), "cache_control": {"type": "ephemeral"}}]


# ---------------------------------------------------------------------------
# Tool definitions (fixed for the whole conversation)
# ---------------------------------------------------------------------------

_CODE_PROP = {"type": "string", "description": "The COMPLETE Python file content for the strategy."}
_SUMMARY_PROP = {"type": "string", "description": "One-line plain-English summary of what this does (shown on the approval card)."}
_MARKET_PROPS = {
    "symbol": {"type": "string", "description": "Any market with saved data, e.g. BTCUSDT, LTCUSDT, ES."},
    "timeframe": {"type": "string", "description": "e.g. 1m, 5m, 15m, 1h, 4h"},
}

TOOLS = [
    {
        "name": "list_strategies",
        "description": "List every registered strategy (id, name, description, archived flag, params). "
                       "Use this to see what already exists before tuning or to avoid id clashes.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "read_strategy",
        "description": "Return the full source code of an existing strategy so you can tune or fix it.",
        "input_schema": {
            "type": "object",
            "properties": {"strategy_id": {"type": "string"}},
            "required": ["strategy_id"], "additionalProperties": False,
        },
    },
    {
        "name": "run_backtest",
        "description": "Back-test a registered strategy on saved historical data and show it on the chart. "
                       "Returns headline stats.",
        "input_schema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string"}, **_MARKET_PROPS,
                "params": {"type": "object", "description": "Setting overrides; omit to use defaults."},
            },
            "required": ["strategy_id", "symbol", "timeframe"], "additionalProperties": False,
        },
    },
    {
        "name": "check_live_parity",
        "description": "The live check: replay the strategy's live part (on_candle) candle by candle and "
                       "compare every BUY / SELL / EXIT_LONG / EXIT_SHORT with the backtest, across a "
                       "simulated restart. Says LIVE-READY only when every candle matches.",
        "input_schema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string"}, **_MARKET_PROPS,
                "params": {"type": "object", "description": "Setting overrides; omit to use defaults."},
                "bars": {"type": "integer", "description": "How many recent candles to check (300-20000, default 2000)."},
            },
            "required": ["strategy_id", "symbol", "timeframe"], "additionalProperties": False,
        },
    },
    {
        "name": "create_strategy",
        "description": "Create a NEW strategy file. Requires user approval. After approval the file is "
                       "written, the registry reloads, a smoke back-test verifies it runs, and the live "
                       "check reports whether it is LIVE-READY.",
        "input_schema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string", "description": "lowercase slug; must equal META.id and the file name."},
                "code": _CODE_PROP, "summary": _SUMMARY_PROP,
            },
            "required": ["strategy_id", "code", "summary"], "additionalProperties": False,
        },
    },
    {
        "name": "edit_strategy",
        "description": "Replace the full contents of an EXISTING strategy file. Requires user approval. "
                       "The previous version is backed up and restored automatically if the new code fails "
                       "to load; the live check runs afterwards.",
        "input_schema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string"}, "code": _CODE_PROP, "summary": _SUMMARY_PROP,
            },
            "required": ["strategy_id", "code", "summary"], "additionalProperties": False,
        },
    },
    {
        "name": "archive_strategy",
        "description": "Hide (or un-hide) a strategy from the default list without deleting it. Requires approval.",
        "input_schema": {
            "type": "object",
            "properties": {
                "strategy_id": {"type": "string"},
                "archived": {"type": "boolean", "description": "true to archive, false to un-archive."},
                "summary": _SUMMARY_PROP,
            },
            "required": ["strategy_id"], "additionalProperties": False,
        },
    },
    {
        "name": "delete_strategy",
        "description": "Delete a strategy file (moved to a recoverable _trash folder). Requires approval.",
        "input_schema": {
            "type": "object",
            "properties": {"strategy_id": {"type": "string"}, "summary": _SUMMARY_PROP},
            "required": ["strategy_id"], "additionalProperties": False,
        },
    },
]


# ---------------------------------------------------------------------------
# Tool execution
# ---------------------------------------------------------------------------

def _market(symbol: str, timeframe: str) -> tuple[str, str]:
    """Normalise and check that saved data exists; raise a fixable message if not."""
    s = (symbol or "").strip().upper()
    tf = (timeframe or "").strip()
    if market_data.broker_for(s, tf) is None:
        tfs = sorted({d["timeframe"] for d in market_data.list_datasets() if d.get("symbol") == s})
        if tfs:
            raise ValueError(f"no saved {tf} data for {s}. It has: {', '.join(tfs)}.")
        raise ValueError(f"no saved data for {s}. It needs downloading first (Downloads page).")
    return s, tf


def _run_backtest(strategy_id: str, symbol: str, timeframe: str, params: dict) -> tuple[dict, dict]:
    """Run a single-strategy backtest via the same path as /api/strategies/run.
    Returns (full_result_for_chart, compact_stats_for_model)."""
    symbol, timeframe = _market(symbol, timeframe)
    broker = market_data.broker_for(symbol, timeframe)
    spec = StrategySpec(strategy_id=strategy_id, symbol=symbol, timeframe=timeframe,
                        params=params or {}, priority=1, broker=broker)
    pres = portfolio_runner.run_portfolio([spec])
    psd = pres["per_strategy"].get(strategy_id, {})
    full = {
        "strategy_id": strategy_id, "symbol": symbol, "timeframe": timeframe,
        "params": psd.get("spec", {}).get("params", params or {}),
        "candles": psd.get("candles", []), "overlays": psd.get("overlays", []),
        "trades": psd.get("trades", []), "equity": psd.get("equity", []),
        "stats": psd.get("stats", {}), "analytics": psd.get("analytics", {}),
    }
    return full, ai_insights._compact_backtest_stats(full)


def _compact_strategy_list() -> list:
    out = []
    for d in strategy_registry.list_strategies():
        out.append({
            "id": d["id"], "name": d["name"], "description": d["description"],
            "kind": d.get("kind"), "archived": d.get("archived", False),
            "params": [{"name": s["name"], "type": s["type"], "default": s["default"]}
                       for s in d.get("schema", [])],
        })
    return out


def _with_live_check(res: dict) -> str:
    """create/edit result for the model: the plain message + the live-check details."""
    live = {k: v for k, v in (res.get("live_check") or {}).items() if k != "summary"}
    return res["message"] + "\n\nLive check details: " + json.dumps(live, default=str)


def _execute_tool(name: str, tool_input: dict, symbol: str, timeframe: str):
    """Run one tool. Returns (content_str, is_error, events) where events is a
    list of (sse_event_name, data) to emit to the client."""
    ti = tool_input or {}
    try:
        if name == "list_strategies":
            return json.dumps(_compact_strategy_list()), False, [("tool_ran", {"name": name, "summary": "Listed strategies"})]

        if name == "read_strategy":
            src = strategy_files.read_strategy_source(ti["strategy_id"])
            if len(src) > _READ_CAP:
                src = src[:_READ_CAP] + "\n# ...(truncated)..."
            return src, False, [("tool_ran", {"name": name, "summary": f"Read {ti['strategy_id']}"})]

        if name == "run_backtest":
            full, compact = _run_backtest(ti["strategy_id"], ti.get("symbol") or symbol,
                                          ti.get("timeframe") or timeframe, ti.get("params") or {})
            return (json.dumps(compact, default=str), False,
                    [("backtest_result", {"result": full}),
                     ("tool_ran", {"name": name, "summary": f"Back-tested {ti['strategy_id']} on {full['symbol']} {full['timeframe']}"})])

        if name == "check_live_parity":
            s, tf = _market(ti.get("symbol") or symbol, ti.get("timeframe") or timeframe)
            res = live_check.check_strategy(ti["strategy_id"], s, tf, ti.get("params") or {},
                                            ti.get("bars") or live_check.DEFAULT_BARS)
            res["summary"] = live_check.summary_line(res)
            return (json.dumps(res, default=str), False,
                    [("tool_ran", {"name": name, "summary": f"Live check {ti['strategy_id']} on {s} {tf}: {res['verdict']}"})])

        if name in ("create_strategy", "edit_strategy"):
            fn = strategy_files.create_strategy if name == "create_strategy" else strategy_files.edit_strategy
            res = fn(ti["strategy_id"], ti["code"], symbol, timeframe)
            verb = "Created" if name == "create_strategy" else "Updated"
            verdict = (res.get("live_check") or {}).get("verdict", "")
            return _with_live_check(res), False, [
                ("strategies_changed", {}),
                ("tool_ran", {"name": name, "summary": f"{verb} {res['strategy_id']} — {verdict}"})]
        if name == "archive_strategy":
            res = strategy_files.archive_strategy(ti["strategy_id"], bool(ti.get("archived", True)))
            return res["message"], False, [("strategies_changed", {}),
                                           ("tool_ran", {"name": name, "summary": res["message"]})]
        if name == "delete_strategy":
            res = strategy_files.delete_strategy(ti["strategy_id"])
            return res["message"], False, [("strategies_changed", {}),
                                           ("tool_ran", {"name": name, "summary": res["message"]})]

        return f"ERROR: unknown tool '{name}'.", True, []
    except (strategy_files.StrategyFileError, live_check.LiveCheckError, ValueError) as e:
        return f"ERROR: {e}", True, []
    except KeyError as e:
        return f"ERROR: strategy not found: {e}", True, []
    except Exception as e:
        log.exception("tool %s failed", name)
        return f"ERROR: {type(e).__name__}: {e}", True, []


# ---------------------------------------------------------------------------
# SSE streaming loop
# ---------------------------------------------------------------------------

def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _friendly_error(e: Exception) -> str:
    """Surface the human-readable message from an Anthropic API error (billing,
    auth, rate limit) instead of the raw exception repr."""
    body = getattr(e, "body", None)
    if isinstance(body, dict):
        msg = (body.get("error") or {}).get("message")
        if msg:
            return msg
    return f"{type(e).__name__}: {e}"


def _block_dict(b) -> dict:
    return b.model_dump(mode="json", exclude_none=True) if hasattr(b, "model_dump") else dict(b)


def serialize_blocks(content) -> list:
    """Response content -> plain dicts we store and send back UNCHANGED.

    Thinking blocks (with their signatures) are kept: in a tool loop they must be
    replayed as they came. Empty text blocks are dropped (the API rejects them as
    input). After a server-side fallback, only text and fallback blocks are kept
    before the LAST fallback block — the declined model's thinking / tool calls
    must not be echoed (the API uses the fallback block's position to validate)."""
    blocks = [_block_dict(b) for b in content]
    blocks = [b for b in blocks if not (b.get("type") == "text" and not (b.get("text") or "").strip())]
    last_fb = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    if last_fb > 0:
        blocks = [b for i, b in enumerate(blocks)
                  if i >= last_fb or b.get("type") in ("text", "fallback")]
    return blocks


def _stream_turn(client, messages):
    """Stream one model turn; yield token SSE; return (assistant_blocks, final_message)."""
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


def _result_block(tool_use_id, content, is_error):
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if is_error:
        block["is_error"] = True
    return block


def _user_turn(text: str, symbol: str, timeframe: str) -> dict:
    # The chart context lives in the (append-only) user turn, never in `system`.
    return {"role": "user", "content": f"[Chart: {symbol} {timeframe}]\n{text}"}


def stream_chat(body: dict) -> Iterator[str]:
    """Main entry — a generator of SSE strings for the route to stream."""
    try:
        client = ai_insights._client()
    except ai_insights.AIDisabledError as e:
        yield _sse("error", {"message": str(e)})
        return

    symbol = (body.get("symbol") or "BTCUSDT")
    timeframe = (body.get("timeframe") or "15m")
    messages = list(body.get("messages") or [])
    user_input = body.get("user_input")
    pending = body.get("pending_action")

    if user_input:
        messages.append(_user_turn(user_input, symbol, timeframe))

    try:
        # Resume after an Approve/Reject: build tool_results for the last
        # assistant turn's tool_use blocks (all in ONE user turn, as the API requires).
        if pending:
            last = messages[-1] if messages else None
            if not (isinstance(last, dict) and last.get("role") == "assistant"):
                yield _sse("error", {"message": "no pending action to resolve."})
                return
            tool_uses = [b for b in last.get("content", [])
                         if isinstance(b, dict) and b.get("type") == "tool_use"]
            result_blocks = []
            for b in tool_uses:
                if b["id"] == pending.get("tool_use_id"):
                    if pending.get("approved"):
                        content, is_err, events = _execute_tool(b["name"], b["input"], symbol, timeframe)
                    else:
                        content, is_err, events = (
                            "The user declined this action. Ask what they'd like to change or try instead.",
                            False, [])
                elif b["name"] in MUTATING_TOOLS:
                    # Only ONE change is approved per card — never run a second one unapproved.
                    content, is_err, events = (
                        "Not run: only one change can be approved at a time. Propose it again on its own.",
                        True, [])
                else:
                    # A safe tool that rode along in the same turn — run it now.
                    content, is_err, events = _execute_tool(b["name"], b["input"], symbol, timeframe)
                for ev in events:
                    yield _sse(*ev)
                result_blocks.append(_result_block(b["id"], content, is_err))
            messages.append({"role": "user", "content": result_blocks})

        # Agentic model loop.
        for _ in range(_MAX_TURNS):
            assistant_blocks, final = yield from _stream_turn(client, messages)

            if final.stop_reason == "refusal":
                # Even the fallback model declined. Don't keep the partial turn.
                cat = getattr(getattr(final, "stop_details", None), "category", None)
                yield _sse("error", {"message": "Claude declined this request"
                                     + (f" ({cat})" if cat else "") + ". Try rephrasing it."})
                yield _sse("state", {"messages": messages})
                yield _sse("done", {})
                return

            if final.stop_reason == "max_tokens":
                # A cut-off tool call can't run; keep the rest of the turn.
                messages.append({"role": "assistant",
                                 "content": [b for b in assistant_blocks if b.get("type") != "tool_use"]
                                 or [{"type": "text", "text": "(cut off)"}]})
                yield _sse("error", {"message": "The reply was cut off (too long). Ask it to continue, "
                                                "or to make the change in smaller steps."})
                yield _sse("state", {"messages": messages})
                yield _sse("done", {})
                return

            messages.append({"role": "assistant", "content": assistant_blocks})
            tool_uses = [b for b in assistant_blocks if b.get("type") == "tool_use"]

            if not tool_uses:
                yield _sse("state", {"messages": messages})
                yield _sse("done", {})
                return

            # A mutating tool needs approval → emit proposal and stop here.
            mut = next((b for b in tool_uses if b["name"] in MUTATING_TOOLS), None)
            if mut:
                yield _sse("proposal", {"tool_use_id": mut["id"], "name": mut["name"], "input": mut["input"]})
                yield _sse("state", {"messages": messages})
                yield _sse("done", {"awaiting_approval": True})
                return

            # All safe → run them, feed results back, continue the loop.
            result_blocks = []
            for b in tool_uses:
                content, is_err, events = _execute_tool(b["name"], b["input"], symbol, timeframe)
                for ev in events:
                    yield _sse(*ev)
                result_blocks.append(_result_block(b["id"], content, is_err))
            messages.append({"role": "user", "content": result_blocks})

        # Hit the turn cap.
        yield _sse("state", {"messages": messages})
        yield _sse("done", {"capped": True})
    except Exception as e:
        log.exception("strategy_builder stream failed")
        yield _sse("error", {"message": _friendly_error(e)})
