"""
AI Strategy Builder: the rules files, the live check, and the chat loop's safety.

  - the rules (backend/skills/strategy-builder/*.md) load in order, README excluded,
    and name the four live actions exactly as live_alerter sends them;
  - the template in 04-template.md is LIVE-READY: its live part (on_candle) sends
    the same actions on the same candles as its backtest, across a restart;
  - the live check catches a strategy with no live part, and one that forgets its
    position on a restart;
  - the Pine example in 05-pine-script.md keeps the template's defaults and the
    four actions, with only a placeholder secret;
  - the conversation stays append-only-safe (system prompt never varies) and a
    second proposed file change is never run without its own approval.

The live-check tests run on the locally cached BTCUSDT 15m file; skipped if missing.
"""
from __future__ import annotations

import os
import re
import types

import pandas as pd
import pytest

from services import live_alerter, live_check
from services import strategy_builder as sb
from services.strategies.base import Strategy

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "data", "binance", "BTCUSDT_15m.parquet")
needs_data = pytest.mark.skipif(not os.path.exists(DATA), reason="BTCUSDT 15m not cached")


def _rule(name: str) -> str:
    with open(os.path.join(sb.RULES_DIR, name), encoding="utf-8") as f:
        return f.read()


def _fenced(text: str, lang: str) -> str:
    m = re.search(rf"```{lang}\n(.*?)```", text, re.S)
    assert m, f"no ```{lang} block"
    return m.group(1)


def _template_class():
    mod = types.ModuleType("_builder_template")
    exec(compile(_fenced(_rule("04-template.md"), "python"), "04-template.md", "exec"), mod.__dict__)
    return next(v for v in vars(mod).values()
                if isinstance(v, type) and issubclass(v, Strategy) and v is not Strategy)


@pytest.fixture(scope="module")
def df():
    return pd.read_parquet(DATA).tail(3000).reset_index(drop=True)


# ---- the rules files --------------------------------------------------------

def test_rules_load_in_order_without_the_readme():
    files = sb.rules_files()
    assert files == sorted(files) and len(files) == 5
    assert all(re.match(r"\d\d-", f) for f in files)
    assert "This README is for people" not in sb.rules_text()


def test_live_actions_doc_names_every_action_the_way_live_sends_it():
    doc = _rule("03-live-actions.md")
    for (side, kind), action in live_alerter._ACTION_MAP.items():
        assert f"**{action}**" in doc
        assert f'Signal(side="{side}", kind="{kind}"' in doc


# ---- the live check ----------------------------------------------------------

@needs_data
def test_template_is_live_ready(df):
    Tmpl = _template_class()
    res = live_check.check(Tmpl, df)
    assert res["live_ready"], res
    assert res["backtest_actions"] >= 10          # it really traded in the window
    # with a stop-loss and longs only: still identical, and the stop changes the trades
    stopped = live_check.check(Tmpl, df, {"stop_loss_pct": 0.5, "sides": {"long": True, "short": False}})
    assert stopped["live_ready"], stopped
    assert stopped["backtest_actions"] != res["backtest_actions"]


@needs_data
def test_live_check_catches_a_strategy_with_no_live_part(df):
    class NoLive(_template_class()):
        def on_candle(self, candle, state):
            return None

    res = live_check.check(NoLive, df)
    assert not res["live_ready"] and res["verdict"] == "NOT LIVE-READY"
    assert res["live_actions"] == 0 and res["differences"]
    assert res["differences"][0]["live"] == "nothing"


@needs_data
def test_live_check_catches_a_position_lost_on_restart(df):
    Tmpl = _template_class()

    class Forgetful(Tmpl):
        """Keeps its memory on the object instead of in `state`: a restart wipes it."""
        def on_candle(self, candle, state):
            if not hasattr(self, "_mem"):
                self._mem = {}
            return Tmpl.on_candle(self, candle, self._mem)

    res = live_check.check(Forgetful, df)
    assert not res["live_ready"]
    assert res["candles_that_differ"] > 0


# ---- the Pine example ---------------------------------------------------------

def test_pine_example_matches_the_template_and_hides_the_secret():
    pine = _fenced(_rule("05-pine-script.md"), "pine")
    defaults = {s.name: s.default for s in _template_class().PARAM_SCHEMA}
    assert re.search(rf'input\.int\({defaults["fast"]}, "Fast MA"', pine)
    assert re.search(rf'input\.int\({defaults["slow"]}, "Slow MA"', pine)
    assert re.search(rf'input\.float\({defaults["stop_loss_pct"]}, "Stop-loss', pine)
    assert "process_orders_on_close=false" in pine and "pyramiding=1" in pine
    for action in live_alerter._ACTION_MAP.values():
        assert f'msg("{action}")' in pine
    # the only secret in the file is the placeholder the user replaces in TradingView
    assert re.findall(r'input\.string\("([^"]*)", "Webhook secret"\)', pine) == ["<YOUR_WEBHOOK_SECRET>"]


# ---- the chat loop ---------------------------------------------------------------

def test_system_prompt_never_depends_on_the_chart():
    assert sb._system() == sb._system()
    assert "BTCUSDT 15m" not in sb._system()[0]["text"]
    assert sb._user_turn("hi", "LTCUSDT", "1h")["content"].startswith("[Chart: LTCUSDT 1h]\n")


def test_fallback_turns_echo_only_text_before_the_switch():
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "a"},
        {"type": "text", "text": "  "},
        {"type": "tool_use", "id": "t1", "name": "list_strategies", "input": {}},
        {"type": "text", "text": "partial"},
        {"type": "fallback", "from": {"model": "x"}, "to": {"model": "y"}},
        {"type": "thinking", "thinking": "", "signature": "b"},
        {"type": "text", "text": "answer"},
    ]
    assert [b["type"] for b in sb.serialize_blocks(blocks)] == ["text", "fallback", "thinking", "text"]
    plain = [blocks[0], blocks[2], blocks[6]]
    assert sb.serialize_blocks(plain) == plain          # no fallback: replayed unchanged


def test_a_second_proposed_change_never_runs_without_approval(monkeypatch):
    ran = []
    monkeypatch.setattr(sb.ai_insights, "_client", lambda: object())
    monkeypatch.setattr(sb, "_execute_tool",
                        lambda name, ti, s, tf: (ran.append(ti["strategy_id"]) or "ok", False, []))

    def fake_turn(client, messages):
        return [{"type": "text", "text": "done"}], types.SimpleNamespace(stop_reason="end_turn")
        yield  # make it a generator, like the real one

    monkeypatch.setattr(sb, "_stream_turn", fake_turn)
    create = lambda i, sid: {"type": "tool_use", "id": i, "name": "create_strategy",
                             "input": {"strategy_id": sid, "code": "", "summary": ""}}
    body = {"messages": [{"role": "user", "content": "make two"},
                         {"role": "assistant", "content": [create("t1", "first"), create("t2", "second")]}],
            "pending_action": {"tool_use_id": "t1", "approved": True}}
    frames = list(sb.stream_chat(body))
    assert ran == ["first"]
    assert any("only one change can be approved" in f for f in frames)
