"""Binance USDT-M futures live feed (Dec 09, 2026): <SYM>.P rules read Binance's
futures prices instead of spot, and their webhooks still carry the plain symbol.
Built ahead of use: no rule on 191 uses it yet."""
import time

import requests

from conftest import make_rule
from services import alerts_daemon, binance_stream, bybit_stream, live_alerter, live_alerts_config
from services import socket_manager as sm_mod
from services.live import live_symbols
from services.live.live_symbols import binance_perp_base, is_live_eligible, webhook_symbol
from services.socket_manager import SocketManager

Q = 900


def test_binance_perp_names():
    assert binance_perp_base("KAVAUSDT.P") == "KAVAUSDT"
    assert binance_perp_base(" kavausdt.p ") == "KAVAUSDT"
    for other in ("KAVAUSDT", "BYBIT.KAVAUSDT.P", "MEXC.KAVAUSDT.P", "KAVA.USDT.P", ""):
        assert binance_perp_base(other) is None, other
    assert webhook_symbol("KAVAUSDT.P") == "KAVAUSDT"


def test_trading_binance_perps_are_live_eligible():
    ok, reason = is_live_eligible("KAVAUSDT.P", "15m")
    assert ok and "Binance USDT-M perpetual" in reason
    ok, reason = is_live_eligible("FOOUSDT.P", "15m")
    assert not ok and "not a trading Binance USDT-M perpetual" in reason
    assert not is_live_eligible("MEXC.KAVAUSDT.P")[0]       # MEXC still has no feed


def test_binance_perp_list_falls_back_like_bybit(monkeypatch):
    def down():
        raise RuntimeError("fapi down")

    monkeypatch.setattr(live_symbols, "_fetch_binance_perps", down)
    assert live_symbols.is_binance_perp("ANYUSDT.P")         # never answered: well-formed accepted
    assert not live_symbols.is_binance_perp("ANYUSDT")


class _Resp:
    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._body


def test_futures_klines_come_from_fapi_and_keep_the_rule_symbol(monkeypatch):
    forming = (int(time.time()) // Q) * Q
    rows = [[(forming - i * Q) * 1000, "1", "2", "0.5", "1.5", "10", (forming - i * Q + Q) * 1000 - 1]
            for i in (3, 2, 1, 0)]                         # oldest first, like Binance
    seen = {}

    def get(url, params=None, timeout=None):
        seen.update(url=url, params=params)
        return _Resp(rows)

    monkeypatch.setattr(requests, "get", get)
    bars = binance_stream.fetch_closed_futures_klines("KAVAUSDT.P", "15m", limit=4, start_time=forming - 3 * Q)
    assert seen["url"] == binance_stream.BINANCE_FUTURES_KLINES_URL
    assert seen["params"]["symbol"] == "KAVAUSDT" and seen["params"]["startTime"] == (forming - 3 * Q) * 1000
    assert [b["time"] for b in bars] == [forming - 3 * Q, forming - 2 * Q, forming - Q]   # forming bar dropped
    assert all(b["symbol"] == "KAVAUSDT.P" for b in bars)


def test_spot_klines_unchanged(monkeypatch):
    seen = {}

    def get(url, params=None, timeout=None):
        seen.update(url=url, params=params)
        return _Resp([])

    monkeypatch.setattr(requests, "get", get)
    binance_stream.fetch_closed_klines("KAVAUSDT", "15m")
    assert seen["url"] == binance_stream.BINANCE_KLINES_URL and seen["params"]["symbol"] == "KAVAUSDT"


def test_futures_stream_url_and_frames():
    got = []
    s = binance_stream.BinanceFuturesKlineStream("KAVAUSDT.P", "15m", got.append)
    # /market, not the old /ws (connects but stays silent); mark price = sign of life.
    assert s._url() == ("wss://fstream.binance.com/market/stream?streams="
                        "kavausdt@kline_15m/kavausdt@markPrice")
    s._on_message(None, '{"stream":"kavausdt@kline_15m","data":{"e":"kline","k":'
                        '{"t":1800000000000,"o":"1","h":"2","l":"0.5","c":"1.5","v":"9","x":true}}}')
    assert got[0]["symbol"] == "KAVAUSDT.P" and got[0]["isClosed"] is True and got[0]["low"] == 0.5
    s._last_msg = 0.0
    s._on_message(None, '{"stream":"kavausdt@markPrice","data":{"e":"markPriceUpdate","p":"0.0221"}}')
    s._on_message(None, "not json")
    assert len(got) == 1 and s._last_msg > 0     # mark price: alive, but no candle
    assert binance_stream.BinanceKlineStream("KAVAUSDT", "15m", got.append)._url() \
        == "wss://stream.binance.com:9443/ws/kavausdt@kline_15m"


def test_futures_stream_drops_a_silent_socket(monkeypatch):
    monkeypatch.setattr(binance_stream, "_WATCHDOG_EVERY", 0.01)
    closed = []
    ws = type("Ws", (), {"close": lambda self: closed.append(True)})()
    s = binance_stream.BinanceFuturesKlineStream("KAVAUSDT.P", "15m", lambda c: None)
    s._ws, s.connected = ws, True
    s._last_msg = time.time()
    s._on_message(ws, '{"data":{"e":"markPriceUpdate"}}')   # any frame counts as alive
    monkeypatch.setattr(binance_stream, "_FUTURES_SILENT_SECONDS", -1)   # now "silent too long"
    s._watchdog(ws)
    assert closed == [True]
    s._ws = object()                            # a replaced socket's watchdog just exits
    s._watchdog(ws)
    assert closed == [True]


def test_payload_and_broker_for_a_binance_perp_rule():
    rule = make_rule(symbol="KAVAUSDT.P")
    assert live_alerter.build_payload(rule, "BUY", rule["symbol"])["symbol"] == "KAVAUSDT"
    live_alerts_config.save_rules([make_rule(name="r1", symbol="KAVAUSDT.P", broker="tradestation")])
    assert live_alerts_config.load_rules()[0]["broker"] == "binance"


def test_live_listener_on_a_binance_perp_builds_the_futures_stream(monkeypatch):
    made = []

    class Dummy:
        def __init__(self, symbol, tf, emit):
            made.append(symbol)

        def start(self):
            pass

        def stop(self):
            pass

        def is_running(self):
            return True

    def forbidden(*a, **k):
        raise AssertionError("wrong stream")

    sio = type("Sio", (), {"emit": lambda *a, **k: None})()
    monkeypatch.setattr(sm_mod, "BinanceFuturesKlineStream", Dummy)
    monkeypatch.setattr(sm_mod, "BinanceKlineStream", forbidden)
    monkeypatch.setattr(sm_mod, "BybitKlineStream", forbidden)
    monkeypatch.setattr(sm_mod, "BacktestStream", forbidden)
    SocketManager(sio).add_listener("live", "KAVAUSDT.P", "15m", lambda c: None)
    assert made == ["KAVAUSDT.P"]


def test_runner_warms_up_from_binance_futures(monkeypatch, fake_sm):
    asked = []
    monkeypatch.setattr(binance_stream, "fetch_closed_futures_klines",
                        lambda s, tf, limit=500, start_time=None: asked.append(s) or [])

    def forbidden(*a, **k):
        raise AssertionError("a <SYM>.P rule must not read spot or Bybit")

    monkeypatch.setattr(binance_stream, "fetch_closed_klines", forbidden)
    monkeypatch.setattr(bybit_stream, "fetch_closed_klines", forbidden)
    rule = make_rule(name="ict-kava-binance-perp", strategy_id="asia_range_breakout_sandbox",
                     symbol="KAVAUSDT.P", timeframe="15m")
    runner = alerts_daemon._HeadlessRunner(rule, fake_sm)
    runner._start_once()
    assert asked == ["KAVAUSDT.P"] and runner.health["phase"] == "live"
