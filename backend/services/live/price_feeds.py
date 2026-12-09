"""
Which exchange a live rule's candles come from — one switch, by symbol
(Dec 09, 2026). Used by the alerts daemon (warm-up and backfill over REST);
socket_manager makes the matching websocket stream.

  SOLUSDT           Binance spot (the default; every rule before Dec 09, 2026)
  SOLUSDT.P         Binance USDT-M perpetual — QuantLab's research name for a Binance perp
  BYBIT.SOLUSDT.P   Bybit USDT perpetual — QuantLab's research name for a Bybit perp

Rule (the user, Dec 09, 2026): a rule reads the prices of the exchange it sends to.
Webhooks still carry the plain name (live_symbols.webhook_symbol).
"""
from __future__ import annotations

from services import binance_stream, bybit_stream
from services.live.live_symbols import binance_perp_base, bybit_perp_base, is_binance_spot


def fetch_closed_klines(symbol: str, timeframe: str, limit: int = 500,
                        start_time: int | None = None) -> list[dict]:
    """Closed klines for a live symbol from its own exchange, oldest first."""
    if bybit_perp_base(symbol):
        return bybit_stream.fetch_closed_klines(symbol, timeframe, limit=limit, start_time=start_time)
    if binance_perp_base(symbol):
        return binance_stream.fetch_closed_futures_klines(symbol, timeframe, limit=limit,
                                                          start_time=start_time)
    return binance_stream.fetch_closed_klines(symbol, timeframe, limit=limit, start_time=start_time)


def has_rest_history(symbol: str) -> bool:
    """True when warm-up / backfill bars can be fetched over REST for this symbol
    (Binance spot pairs, Binance and Bybit perps; not TradeStation CSV feeds)."""
    return bool(bybit_perp_base(symbol) or binance_perp_base(symbol)) or is_binance_spot(symbol)
