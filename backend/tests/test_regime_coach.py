"""
Regime Coach (services/regime_coach.py) — offline checks, no API calls:
  - the coach's tools only ever read Tune-period candles (rewrite every price from the
    check date on and nothing it sees changes);
  - tool inputs are validated (they stream unvalidated);
  - the system prompt is the same on every request, and the context rides in the user turn.
"""
from __future__ import annotations

import json

import numpy as np
import pytest

from services import regime_coach as rc
from services import regime_studio as rs
from tests.test_regime_studio import _random_walk

CHECK_AT = 3000


@pytest.fixture
def coin(monkeypatch):
    holder = {"df": _random_walk(n=4500, seed=21)}
    monkeypatch.setattr(rs, "_load", lambda s, tf: (holder["df"].copy(), "fake"))
    return holder


def _ctx(df):
    return {"symbol": "FAKE", "timeframe": "1h", "method": "breakout", "knobs": {},
            "answer": rs._answer_params({}), "check_start": int(df.time[CHECK_AT]), "trials": 0}


@pytest.mark.parametrize("name,inp", [
    ("score_settings", {"method": "breakout"}),
    ("sweep_setting", {"method": "ma_slope", "knob": "ma_length", "values": [30, 50, 70]}),
    ("coin_flip", {"method": "adx_trend"}),
    ("scorecard", {"method": "breakout", "symbols": ["FAKE"], "timeframes": ["1h"]}),
])
def test_tools_only_see_tune_candles(coin, name, inp):
    df = coin["df"]
    a, err_a, _ = rc._execute_tool(name, inp, _ctx(df))
    assert not err_a, a
    df2 = df.copy()
    rng = np.random.default_rng(5)
    for col in ("open", "high", "low", "close"):
        df2.loc[CHECK_AT:, col] = df2.loc[CHECK_AT:, col] * np.exp(np.cumsum(rng.normal(0, 0.03, len(df) - CHECK_AT)))
    coin["df"] = df2
    b, _, _ = rc._execute_tool(name, inp, _ctx(df2))
    assert a == b


def test_bad_inputs_are_errors(coin):
    ctx = _ctx(coin["df"])
    for inp in ({"method": "nope"}, {"method": "breakout", "knobs": {"ma_length": 9}},
                {"method": "breakout", "knobs": {"entry_lookback": "big"}}):
        out, err, _ = rc._execute_tool("score_settings", inp, ctx)
        assert err and out.startswith("ERROR")
    out, err, _ = rc._execute_tool("sweep_setting", {"method": "breakout", "knob": "entry_lookback",
                                                     "values": [10]}, ctx)
    assert err


def test_proposal_is_clamped_and_shown(coin):
    out, err, events = rc._execute_tool("propose_settings", {
        "method": "breakout", "knobs": {"entry_lookback": 99999}, "reason": "test"}, _ctx(coin["df"]))
    assert not err
    (name, data), = events
    assert name == "proposal" and data["knobs"]["entry_lookback"] == 300 and data["knobs"]["exit_lookback"] == 10


def test_system_prompt_is_static_and_context_rides_in_the_user_turn():
    assert rc.system_text() == rc.system_text()
    assert "entry_lookback" in rc.system_text()
    assert all(t["eager_input_streaming"] for t in rc.TOOLS)
    ctx = rc._context({"symbol": "ethusdt", "timeframe": "4h", "method": "breakout",
                       "knobs": {"entry_lookback": 30}, "trials": 4})
    turn = rc._user_turn("hello", ctx)
    assert turn["content"].startswith("[Studio: ETHUSDT 4h · on screen: breakout")
    assert "settings tried so far: 4" in turn["content"] and turn["content"].endswith("\nhello")
    assert json.loads(json.dumps(rc.TOOLS))   # tools are plain JSON


def test_routes_import_and_coach_route_exists():
    from routes.market_lab_routes import market_lab_bp
    from flask import Flask
    app = Flask(__name__)
    app.register_blueprint(market_lab_bp)
    rules = {r.rule for r in app.url_map.iter_rules()}
    for path in ("coach", "scorecard", "trade-it", "coin-flip", "live-check"):
        assert f"/api/marketlab/regime-studio/{path}" in rules
