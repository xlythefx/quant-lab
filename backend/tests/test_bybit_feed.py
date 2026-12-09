"""Bybit USDT-perp live feed (Dec 09, 2026): BYBIT.<SYM>.P rules read Bybit's own
futures prices, and their webhooks still carry the plain symbol."""
import json
import time

import pytest
import requests

from conftest import make_rule
from services import alerts_daemon, bybit_stream, live_alerter, live_alerts_config
from services import socket_manager as sm_mod
from services.live import live_symbols
from services.live.live_symbols import bybit_perp_base, is_live_eligible, webhook_symbol
from services.socket_manager import SocketManager

Q = 900  # 15m


# ---- naming --------------------------------------------------------------------------

def test_bybit_perp_names_map_to_the_exchange_symbol():
    assert bybit_perp_base("BYBIT.KAVAUSDT.P") == "KAVAUSDT"
    assert bybit_perp_base(" bybit.kavausdt.p ") == "KAVAUSDT"
    for other in ("KAVAUSDT", "BYBIT.KAVAUSDT", "KAVAUSDT.P", "MEXC.KAVAUSDT.P", ""):  # KAVAUSDT.P = Binance
        assert bybit_perp_base(other) is None, other
    assert webhook_symbol("BYBIT.KAVAUSDT.P") == "KAVAUSDT"
    assert webhook_symbol("SOLUSDT") == "SOLUSDT"
    assert webhook_symbol("@ES") == "@ES"


# ---- eligibility -----------------------------------------------------------------------

def test_trading_bybit_perps_are_live_eligible():
    ok, reason = is_live_eligible("BYBIT.KAVAUSDT.P", "15m")
    assert ok and "Bybit USDT perpetual" in reason
    ok, reason = is_live_eligible("BYBIT.FOOUSDT.P", "15m")
    assert not ok and "not a trading Bybit USDT perpetual" in reason
    # Other research names are still refused.
    for sym in ("BYBIT.LTCUSDT", "MEXC.LTCUSDT.P"):
        assert not is_live_eligible(sym)[0], sym


def test_bybit_list_cached_and_last_good_kept(monkeypatch):
    calls = []

    def fetch():
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("bybit down")
        return {"KAVAUSDT"}

    monkeypatch.setattr(live_symbols, "_fetch_bybit_linear", fetch)
    for _ in range(3):
        assert live_symbols.is_bybit_perp("BYBIT.KAVAUSDT.P")
    assert len(calls) == 1                                   # cached
    live_symbols._bybit_cache["expires"] = 0                 # force a refetch that fails
    assert live_symbols.is_bybit_perp("BYBIT.KAVAUSDT.P")    # last good list kept
    assert not live_symbols.is_bybit_perp("BYBIT.FOOUSDT.P")


def test_bybit_never_answered_accepts_well_formed_names(monkeypatch):
    def down():
        raise RuntimeError("bybit down")

    monkeypatch.setattr(live_symbols, "_fetch_bybit_linear", down)
    assert live_symbols.is_bybit_perp("BYBIT.ANYUSDT.P")
    assert not live_symbols.is_bybit_perp("ANYUSDT")


# ---- REST klines -----------------------------------------------------------------------

class _Resp:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def test_fetch_closed_klines_oldest_first_and_drops_the_forming_bar(monkeypatch):
    forming = (int(time.time()) // Q) * Q
    rows = [[str((forming - i * Q) * 1000), "1", "2", "0.5", str(1.5 + i), "10", "15"] for i in range(4)]
    seen = {}

    def get(url, params=None, timeout=None):
        seen.update(url=url, params=params)
        return _Resp({"retCode": 0, "result": {"list": rows}})       # newest first, like Bybit

    monkeypatch.setattr(requests, "get", get)
    bars = bybit_stream.fetch_closed_klines("BYBIT.KAVAUSDT.P", "15m", limit=4)
    assert seen["url"] == bybit_stream.BYBIT_KLINE_URL
    assert seen["params"]["category"] == "linear" and seen["params"]["symbol"] == "KAVAUSDT"
    assert seen["params"]["interval"] == "15"
    assert [b["time"] for b in bars] == [forming - 3 * Q, forming - 2 * Q, forming - Q]
    assert all(b["isClosed"] and b["symbol"] == "BYBIT.KAVAUSDT.P" for b in bars)
    assert bars[-1]["close"] == 2.5


def test_fetch_with_start_time_asks_for_the_window_after_it(monkeypatch):
    seen = {}

    def get(url, params=None, timeout=None):
        seen.update(params)
        return _Resp({"retCode": 0, "result": {"list": []}})

    monkeypatch.setattr(requests, "get", get)
    bybit_stream.fetch_closed_klines("BYBIT.KAVAUSDT.P", "15m", limit=1000, start_time=1_800_000_000)
    assert seen["start"] == 1_800_000_000_000
    assert seen["end"] == (1_800_000_000 + 1000 * Q) * 1000 - 1


def test_fetch_raises_on_a_bybit_error(monkeypatch):
    monkeypatch.setattr(requests, "get",
                        lambda *a, **k: _Resp({"retCode": 10001, "retMsg": "params error"}))
    with pytest.raises(RuntimeError, match="10001"):
        bybit_stream.fetch_closed_klines("BYBIT.KAVAUSDT.P", "15m")


# ---- websocket frames ------------------------------------------------------------------

def test_stream_parses_kline_frames_and_ignores_control_replies():
    got = []
    s = bybit_stream.BybitKlineStream("BYBIT.KAVAUSDT.P", "15m", got.append)
    assert s._topic == "kline.15.KAVAUSDT"
    frame = {"topic": "kline.15.KAVAUSDT", "type": "snapshot", "data": [{
        "start": 1_800_000_000_000, "end": 1_800_000_899_999, "interval": "15",
        "open": "0.0221", "close": "0.02215", "high": "0.0222", "low": "0.02205",
        "volume": "1000", "turnover": "22", "confirm": True, "timestamp": 1_800_000_900_000}]}
    s._on_message(None, json.dumps(frame))
    s._on_message(None, json.dumps({"op": "ping", "success": True, "ret_msg": "pong"}))
    s._on_message(None, json.dumps({"topic": "kline.15.BTCUSDT", "data": [frame["data"][0]]}))
    assert len(got) == 1
    c = got[0]
    assert c["time"] == 1_800_000_000 and c["isClosed"] is True
    assert c["low"] == 0.02205 and c["close"] == 0.02215
    assert c["symbol"] == "BYBIT.KAVAUSDT.P" and c["timeframe"] == "15m"


# ---- wiring ------------------------------------------------------------------------------

def test_webhook_payload_carries_the_plain_symbol():
    rule = make_rule(symbol="BYBIT.KAVAUSDT.P", broker="bybit")
    assert live_alerter.build_payload(rule, "BUY", rule["symbol"])["symbol"] == "KAVAUSDT"
    rule["payload_template"] = '{"ticker": "{{symbol}}", "action": "{{action}}"}'
    assert live_alerter.build_payload(rule, "BUY", rule["symbol"])["ticker"] == "KAVAUSDT"
    plain = make_rule()
    assert live_alerter.build_payload(plain, "BUY", "SOLUSDT")["symbol"] == "SOLUSDT"


def test_saved_bybit_perp_rule_is_broker_bybit():
    live_alerts_config.save_rules([make_rule(name="r1", symbol="BYBIT.KAVAUSDT.P", broker="binance"),
                                   make_rule(name="r2")])
    by_name = {r["name"]: r for r in live_alerts_config.load_rules()}
    assert by_name["r1"]["symbol"] == "BYBIT.KAVAUSDT.P" and by_name["r1"]["broker"] == "bybit"
    assert by_name["r2"]["broker"] == "binance"


def test_live_listener_on_a_bybit_perp_builds_the_bybit_stream(monkeypatch):
    made = []

    class Dummy:
        def __init__(self, symbol, tf, emit):
            made.append((type(self).__name__, symbol, tf))

        def start(self):
            pass

        def stop(self):
            pass

        def is_running(self):
            return True

    def forbidden(*a, **k):
        raise AssertionError("wrong stream")

    sio = type("Sio", (), {"emit": lambda *a, **k: None})()
    monkeypatch.setattr(sm_mod, "BybitKlineStream", Dummy)
    monkeypatch.setattr(sm_mod, "BinanceKlineStream", forbidden)
    monkeypatch.setattr(sm_mod, "BacktestStream", forbidden)
    SocketManager(sio).add_listener("live", "BYBIT.KAVAUSDT.P", "15m", lambda c: None)
    assert made == [("Dummy", "BYBIT.KAVAUSDT.P", "15m")]


def test_runner_warms_up_from_bybit_rest(monkeypatch, fake_sm):
    asked = []

    def fake_bybit(symbol, tf, limit=500, start_time=None):
        asked.append((symbol, tf, limit))
        return []

    def binance_forbidden(*a, **k):
        raise AssertionError("a Bybit perp rule must not read Binance spot")

    monkeypatch.setattr(bybit_stream, "fetch_closed_klines", fake_bybit)
    from services import binance_stream
    monkeypatch.setattr(binance_stream, "fetch_closed_klines", binance_forbidden)
    rule = make_rule(name="ict-kava-bybit", strategy_id="asia_range_breakout_sandbox",
                     symbol="BYBIT.KAVAUSDT.P", timeframe="15m", broker="bybit")
    runner = alerts_daemon._HeadlessRunner(rule, fake_sm)
    runner._start_once()
    assert asked and asked[0][0] == "BYBIT.KAVAUSDT.P" and asked[0][1] == "15m"
    assert runner.health["phase"] == "live" and len(fake_sm.listeners) == 1
