"""
Which symbols may run LIVE (real webhooks) — one helper, used everywhere.

Live = exchange klines over a websocket, from one of two feeds:
  - Binance spot (the default): a plain name such as SOLUSDT, live-eligible when it
    is a TRADING spot pair per the public exchangeInfo endpoint (cached in memory
    ~6h; if Binance can't be reached we fall back to the small curated catalog in
    data/assets/binance.json and try again in a few minutes).
  - Bybit USDT perpetual (since Dec 09, 2026): QuantLab's research name for a Bybit
    perp, BYBIT.SOLUSDT.P (the Downloads page / data/bybit_perp/ naming), live-
    eligible when SOLUSDT is a Trading linear perpetual per Bybit instruments-info.
    Webhooks still carry the exchange's own name (SOLUSDT): webhook_symbol().
  - Binance USDT-M perpetual (since Dec 09, 2026): the research name SOLUSDT.P,
    live-eligible when SOLUSDT is a TRADING PERPETUAL per fapi exchangeInfo.

NOT live-eligible on the server:
  - other research names with an exchange prefix / perp suffix (MEXC.*, BYBIT.*
    spot) — there's no live feed for them here;
  - CME futures (ES/NQ/CL/GC) — UNLESS a TradeStation CSV feed file actually
    exists for them (only true on the Windows dev box).

Why it matters: when a live stream can't be built, the old code silently fell
back to REPLAYING HISTORY — and replayed bars fire real webhooks. Every live
path now asks is_live_eligible() first and refuses instead.
"""
from __future__ import annotations

import logging
import re
import time
from threading import Lock

import requests

log = logging.getLogger(__name__)

EXCHANGE_INFO_URL = "https://api.binance.com/api/v3/exchangeInfo"
BYBIT_INSTRUMENTS_URL = "https://api.bybit.com/v5/market/instruments-info"
BINANCE_FUTURES_INFO_URL = "https://fapi.binance.com/fapi/v1/exchangeInfo"
_TTL_SECONDS = 6 * 3600          # a good exchangeInfo answer is trusted this long
_RETRY_AFTER_FAIL = 300          # after a failed fetch, try again in 5 min
_PLAIN = re.compile(r"^[A-Z0-9]{2,20}$")   # SOLUSDT yes; MEXC.SOLUSDT / SOLUSDT.P no
_BYBIT_PERP = re.compile(r"^BYBIT\.([A-Z0-9]{2,20})\.P$")   # BYBIT.SOLUSDT.P -> SOLUSDT
_BINANCE_PERP = re.compile(r"^([A-Z0-9]{2,20})\.P$")         # SOLUSDT.P -> SOLUSDT (Binance USDT-M)

_lock = Lock()
_cache: dict = {"pairs": None, "expires": 0.0, "source": ""}
_bybit_cache: dict = {"pairs": None, "expires": 0.0}
_binance_perp_cache: dict = {"pairs": None, "expires": 0.0}


def bybit_perp_base(symbol: str) -> str | None:
    """'BYBIT.SOLUSDT.P' -> 'SOLUSDT' (the name Bybit knows); None for anything else."""
    m = _BYBIT_PERP.match((symbol or "").strip().upper())
    return m.group(1) if m else None


def binance_perp_base(symbol: str) -> str | None:
    """'SOLUSDT.P' -> 'SOLUSDT' (Binance USDT-M perpetual); None for anything else."""
    m = _BINANCE_PERP.match((symbol or "").strip().upper())
    return m.group(1) if m else None


def webhook_symbol(symbol: str) -> str:
    """The symbol a webhook carries: the exchange's own name. A perp rule reads
    BYBIT.SOLUSDT.P or SOLUSDT.P but tells the broker SOLUSDT; everything else as is."""
    return bybit_perp_base(symbol) or binance_perp_base(symbol) or symbol


def _fetch_exchange_info() -> dict[str, str]:
    """{symbol: quoteAsset} for every TRADING Binance spot pair."""
    r = requests.get(EXCHANGE_INFO_URL, timeout=10)
    r.raise_for_status()
    out = {}
    for s in r.json().get("symbols", []):
        if s.get("status") == "TRADING" and s.get("isSpotTradingAllowed", True):
            out[str(s["symbol"]).upper()] = str(s.get("quoteAsset") or "").upper()
    if not out:
        raise ValueError("exchangeInfo listed no TRADING spot pairs")
    return out


def _catalog_fallback() -> dict[str, str]:
    """The curated data/assets/binance.json pairs (used when Binance is unreachable)."""
    try:
        from services import assets
        return {sym.upper(): (meta.quote or "").upper()
                for sym, meta in assets.for_broker("binance").items()}
    except Exception:
        log.exception("[live_symbols] could not read the binance.json catalog")
        return {}


def binance_spot_pairs() -> dict[str, str]:
    """{symbol: quoteAsset} of tradable Binance spot pairs (cached)."""
    now = time.time()
    with _lock:
        if _cache["pairs"] is not None and now < _cache["expires"]:
            return _cache["pairs"]
        previous, prev_source = _cache["pairs"], _cache["source"]
    try:
        pairs, ttl, source = _fetch_exchange_info(), _TTL_SECONDS, "exchangeInfo"
    except Exception as e:
        log.warning("[live_symbols] Binance exchangeInfo fetch failed (%s) — using fallback", e)
        ttl = _RETRY_AFTER_FAIL
        if previous and prev_source.startswith("exchangeInfo"):
            pairs, source = previous, "exchangeInfo (stale)"   # an old full list beats the tiny catalog
        else:
            pairs, source = _catalog_fallback(), "binance.json"
    with _lock:
        _cache.update(pairs=pairs, expires=now + ttl, source=source)
    return pairs


def is_binance_spot(symbol: str) -> bool:
    s = (symbol or "").strip().upper()
    return bool(_PLAIN.match(s)) and s in binance_spot_pairs()


def _fetch_bybit_linear() -> set[str]:
    """Every Trading Bybit USDT linear perpetual (instruments-info is paginated)."""
    out: set[str] = set()
    cursor = ""
    for _ in range(20):
        params = {"category": "linear", "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        r = requests.get(BYBIT_INSTRUMENTS_URL, params=params, timeout=10)
        r.raise_for_status()
        body = r.json()
        if body.get("retCode") != 0:
            raise ValueError(f"Bybit instruments-info retCode {body.get('retCode')}: {body.get('retMsg')}")
        result = body.get("result") or {}
        for s in result.get("list") or []:
            if s.get("status") == "Trading" and s.get("contractType") == "LinearPerpetual":
                out.add(str(s["symbol"]).upper())
        cursor = result.get("nextPageCursor") or ""
        if not cursor:
            break
    if not out:
        raise ValueError("instruments-info listed no Trading linear perpetuals")
    return out


def _fetch_binance_perps() -> set[str]:
    """Every TRADING Binance USDT-M perpetual, per fapi exchangeInfo."""
    r = requests.get(BINANCE_FUTURES_INFO_URL, timeout=10)
    r.raise_for_status()
    out = {str(s["symbol"]).upper() for s in r.json().get("symbols", [])
           if s.get("status") == "TRADING" and s.get("contractType") == "PERPETUAL"}
    if not out:
        raise ValueError("fapi exchangeInfo listed no TRADING perpetuals")
    return out


def _cached_perps(cache: dict, fetch, label: str) -> set[str] | None:
    """A perp list (cached ~6h). On a failed fetch the last good list is kept;
    None when the exchange has never answered since startup."""
    now = time.time()
    with _lock:
        if cache["pairs"] is not None and now < cache["expires"]:
            return cache["pairs"]
        previous = cache["pairs"]
    try:
        pairs, ttl = fetch(), _TTL_SECONDS
    except Exception as e:
        log.warning("[live_symbols] %s fetch failed (%s)", label, e)
        pairs, ttl = previous, _RETRY_AFTER_FAIL
    with _lock:
        cache.update(pairs=pairs, expires=now + ttl)
    return pairs


def bybit_linear_pairs() -> set[str] | None:
    """Trading Bybit linear perps (cached; None if Bybit never answered)."""
    return _cached_perps(_bybit_cache, _fetch_bybit_linear, "Bybit instruments-info")


def binance_perp_pairs() -> set[str] | None:
    """Trading Binance USDT-M perps (cached; None if Binance never answered)."""
    return _cached_perps(_binance_perp_cache, _fetch_binance_perps, "Binance fapi exchangeInfo")


def is_bybit_perp(symbol: str) -> bool:
    """BYBIT.<SYM>.P whose <SYM> is a Trading Bybit linear perpetual. While Bybit
    has never answered, a well-formed name is accepted: its feed is still a real
    websocket (never a replay), and an unknown name simply gets no bars."""
    base = bybit_perp_base(symbol)
    if not base:
        return False
    pairs = bybit_linear_pairs()
    return True if pairs is None else base in pairs


def is_binance_perp(symbol: str) -> bool:
    """<SYM>.P whose <SYM> is a TRADING Binance USDT-M perpetual. Same fallback as
    is_bybit_perp while Binance futures has never answered."""
    base = binance_perp_base(symbol)
    if not base:
        return False
    pairs = binance_perp_pairs()
    return True if pairs is None else base in pairs


def _ts_csv_exists(symbol: str, timeframe: str | None) -> bool:
    """A TradeStation live CSV for this symbol (and timeframe, when given) is on disk."""
    try:
        from services.ts_csv_stream import ROOT, _csv_path
    except Exception:
        return False
    if timeframe:
        return _csv_path(symbol, timeframe).exists()
    sym = symbol.lstrip("@")
    folder = ROOT / sym
    return folder.is_dir() and any(folder.glob(f"{sym}_*_live.csv"))


def is_live_eligible(symbol: str, timeframe: str | None = None) -> tuple[bool, str]:
    """(ok, reason). The single gate every live path (stream, daemon, deploy
    validation) goes through."""
    s = (symbol or "").strip().upper()
    if not s:
        return False, "symbol is required"
    if is_binance_spot(s):
        return True, f"{s} is a trading Binance spot pair"
    base = bybit_perp_base(s)
    if base:
        if is_bybit_perp(s):
            return True, f"{base} is a trading Bybit USDT perpetual"
        return False, f"{base} is not a trading Bybit USDT perpetual — there is no live feed for {s}"
    base = binance_perp_base(s)
    if base:
        if is_binance_perp(s):
            return True, f"{base} is a trading Binance USDT-M perpetual"
        return False, f"{base} is not a trading Binance USDT-M perpetual — there is no live feed for {s}"
    if _ts_csv_exists(s, timeframe):
        return True, f"{s} has a TradeStation CSV live feed on this machine"
    if not _PLAIN.match(s):
        return False, (f"{s} is a research symbol (exchange prefix / .P perp suffix) — live runs "
                       f"only on plain Binance spot pairs such as SOLUSDT, Binance perps as "
                       f"SOLUSDT.P, or Bybit perps as BYBIT.SOLUSDT.P")
    return False, f"{s} is not a trading Binance spot pair — there is no live feed for it on this server"


def deployable_usdt_symbols() -> list[str]:
    """Sorted USDT-quoted Binance spot pairs — what the Deploy modal offers."""
    pairs = binance_spot_pairs()
    return sorted(s for s, q in pairs.items() if q == "USDT" or (not q and s.endswith("USDT")))
