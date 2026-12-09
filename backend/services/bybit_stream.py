"""
Live Bybit USDT-perpetual (linear) klines — the Bybit twin of binance_stream.py
(Dec 09, 2026). Used for rules whose symbol is a Bybit perp, BYBIT.<SYM>.P.

  REST       https://api.bybit.com/v5/market/kline?category=linear  (warm-up + backfill)
  WebSocket  wss://stream.bybit.com/v5/public/linear, topic kline.<interval>.<SYM>

Bybit pushes the forming candle about once a second, then a frame with
confirm == true when it closes. Unlike Binance, Bybit wants an application
heartbeat ({"op": "ping"}) every 20 s; a socket that has said nothing for a
minute is closed and reopened.

Resilience matches the Binance stream: reconnects forever with exponential
backoff (capped at 60 s), resets the backoff once stable, and tells listeners
{"__event": "reconnected"} so the live runners backfill missed bars via REST.

Candles carry the RULE's symbol (BYBIT.SOLUSDT.P), so they land on the same
stream key the runner listens on; the webhook symbol is derived separately
(live_symbols.webhook_symbol).
"""
import json
import logging
import threading
import time
from typing import Callable, Dict

import requests
from websocket import WebSocketApp, WebSocketConnectionClosedException

from config import TIMEFRAME_SECONDS
from services.stream_base import CandleStream
from services.live import live_store
from services.live.live_symbols import bybit_perp_base

log = logging.getLogger(__name__)

BYBIT_KLINE_URL = "https://api.bybit.com/v5/market/kline"
BYBIT_WS_URL = "wss://stream.bybit.com/v5/public/linear"

# QuantLab timeframe -> Bybit interval.
_INTERVALS = {"1m": "1", "3m": "3", "5m": "5", "15m": "15", "30m": "30", "1h": "60",
              "2h": "120", "4h": "240", "6h": "360", "12h": "720", "1d": "D"}

_MAX_BACKOFF_SECONDS = 60
_STABLE_MSG_THRESHOLD = 5   # consecutive good messages before backoff resets
_PING_SECONDS = 20          # Bybit's recommended heartbeat
_SILENT_SECONDS = 60        # no message at all for this long -> reconnect


def _base(symbol: str) -> str:
    base = bybit_perp_base(symbol)
    if not base:
        raise ValueError(f"{symbol} is not a Bybit perp symbol (expected BYBIT.<SYM>.P)")
    return base


def _interval(timeframe: str) -> str:
    try:
        return _INTERVALS[timeframe]
    except KeyError:
        raise ValueError(f"timeframe {timeframe} has no Bybit kline interval") from None


def fetch_closed_klines(symbol: str, timeframe: str, limit: int = 500,
                        start_time: int | None = None) -> list[Dict]:
    """Recent CLOSED Bybit linear klines, oldest first, as the same candle dicts
    the websocket emits (isClosed=True). The still-forming bar is dropped.
    `start_time` (epoch s) asks for the bars opening at/after it (one page)."""
    base = _base(symbol)
    period = int(TIMEFRAME_SECONDS[timeframe])
    limit = max(1, min(1000, int(limit)))
    params = {"category": "linear", "symbol": base, "interval": _interval(timeframe), "limit": limit}
    if start_time is not None:
        # Bybit pages newest-first; pin both ends so a page is exactly the window after start.
        params["start"] = int(start_time) * 1000
        params["end"] = (int(start_time) + limit * period) * 1000 - 1
    r = requests.get(BYBIT_KLINE_URL, params=params, timeout=10)
    r.raise_for_status()
    body = r.json()
    if body.get("retCode") != 0:
        raise RuntimeError(f"Bybit kline retCode {body.get('retCode')}: {body.get('retMsg')}")
    now = time.time()
    out = []
    # Each row: [startTime ms, open, high, low, close, volume, turnover], newest first.
    for k in sorted((body.get("result") or {}).get("list") or [], key=lambda k: int(k[0])):
        t = int(k[0]) // 1000
        if t + period > now:      # still forming
            continue
        out.append({
            "time": t,
            "open": float(k[1]),
            "high": float(k[2]),
            "low": float(k[3]),
            "close": float(k[4]),
            "volume": float(k[5]),
            "isClosed": True,
            "mode": "live",
            "symbol": symbol.upper(),
            "timeframe": timeframe,
        })
    return out


class BybitKlineStream(CandleStream):
    def __init__(self, symbol: str, timeframe: str, on_update: Callable[[Dict], None]):
        super().__init__(symbol, timeframe, on_update)
        self._topic = f"kline.{_interval(timeframe)}.{_base(symbol)}"
        self._ws: WebSocketApp | None = None
        self._attempts = 0
        self._stable_count = 0
        self._last_msg = 0.0
        self.connected = False

    # ---- websocket callbacks -------------------------------------------------
    def _on_message(self, _ws, raw):
        self._last_msg = time.time()
        try:
            payload = json.loads(raw)
        except Exception:
            log.warning("[%s] unreadable frame: %.200s", self._name(), raw)
            return
        if payload.get("topic") != self._topic:
            # Control replies: {"op": "subscribe" | "ping", "success": ...}
            if payload.get("op") == "subscribe" and not payload.get("success"):
                log.warning("[%s] subscribe refused: %s", self._name(), payload.get("ret_msg"))
            return
        self._stable_count += 1
        if self._stable_count >= _STABLE_MSG_THRESHOLD:
            self._attempts = 0   # proven stable — reset backoff counter
            self._stable_count = 0
        for k in payload.get("data") or []:
            try:
                candle = {
                    "time": int(k["start"]) // 1000,
                    "open": float(k["open"]),
                    "high": float(k["high"]),
                    "low": float(k["low"]),
                    "close": float(k["close"]),
                    "volume": float(k["volume"]),
                    "isClosed": bool(k.get("confirm")),
                    "mode": "live",
                    "symbol": self.symbol,
                    "timeframe": self.timeframe,
                }
            except Exception as e:
                log.exception("Failed to parse Bybit kline frame: %s", e)
                continue
            self.on_update(candle)

    def _on_error(self, _ws, err):
        self._stable_count = 0
        self.connected = False
        log.warning("[%s] ws error: %s", self._name(), err)

    def _on_close(self, _ws, code, reason):
        self.connected = False
        log.info("[%s] ws closed code=%s reason=%s", self._name(), code, reason)

    def _on_open(self, ws):
        self.connected = True
        self._last_msg = time.time()
        log.info("[%s] ws open", self._name())
        ws.send(json.dumps({"op": "subscribe", "args": [self._topic]}))
        threading.Thread(target=self._heartbeat, args=(ws,), name=f"{self._name()}-ping",
                         daemon=True).start()
        # First connect is _attempts == 0; above that we dropped and recovered.
        if self._attempts > 0:
            try:
                live_store.add_activity(
                    "reconnect", symbol=self.symbol,
                    detail=f"{self.timeframe} Bybit stream reconnected (attempt {self._attempts})",
                )
            except Exception:
                log.debug("[%s] reconnect activity log failed", self._name(), exc_info=True)
            # Tell the live runners so they backfill bars that closed while we were down.
            self.on_update({"__event": "reconnected", "symbol": self.symbol,
                            "timeframe": self.timeframe})

    def _heartbeat(self, ws):
        """App-level ping every 20 s for THIS socket; closes it when it goes silent."""
        while not self._stop.wait(_PING_SECONDS):
            if self._ws is not ws or not self.connected:
                return
            if time.time() - self._last_msg > _SILENT_SECONDS:
                log.warning("[%s] no message for %ds — reconnecting", self._name(), _SILENT_SECONDS)
                try:
                    ws.close()
                except Exception:
                    pass
                return
            try:
                ws.send(json.dumps({"op": "ping"}))
            except Exception:
                return

    # ---- lifecycle -----------------------------------------------------------
    def stop(self):
        super().stop()
        self.connected = False
        try:
            if self._ws:
                self._ws.close()
        except Exception:
            pass

    def _run(self):
        while not self._stop.is_set():
            try:
                self._ws = WebSocketApp(
                    BYBIT_WS_URL,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_error=self._on_error,
                    on_close=self._on_close,
                )
                self._ws.run_forever()
            except WebSocketConnectionClosedException as e:
                log.warning("[%s] connection closed: %s", self._name(), e)
            except Exception as e:
                log.exception("[%s] run_forever crashed: %s", self._name(), e)
            self.connected = False

            if self._stop.is_set():
                break

            self._attempts += 1
            delay = min(_MAX_BACKOFF_SECONDS, 2 ** min(self._attempts, 6))
            log.info("[%s] reconnecting in %ds (attempt %d)", self._name(), delay, self._attempts)
            self._stop.wait(delay)
