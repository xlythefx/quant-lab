"""
Build "Corrected Gold": the Databento GC front-month series with the contract-roll jumps removed.

Why: data/databento/GC_{15m,1h}.parquet is GC.v.0 (volume-rolled front month), NOT price-adjusted.
Every ~2 months the series switches to the next contract, which usually trades higher (contango),
so the chart jumps up by the gap between the two contracts. A backtest holding a long through that
jump books profit nobody could earn. Over 2015-2026 it adds a fake ~+$40k per contract.

How (difference back-adjustment, same as the CL databento_v2 build):
  1. Exact roll dates come from Databento's free symbology lookup for GC.v.0.
  2. GC.v.1 (the next contract) 1h bars give the real gap at each roll: spread = v1 - v0 on the last
     bar before the switch. We check v.1 on that bar IS the contract v.0 switches to.
  3. Every bar before a roll is shifted by that roll's spread (summed over later rolls), so the
     newest prices are unchanged and the series is continuous.

Output: data/databento_v2/CORRECTED_GOLD_{15m,1h}.parquet (symbol CORRECTED_GOLD, catalog entry in
data/assets/databento_v2.json). The raw GC files are left untouched.

    python scripts/build_corrected_gold.py            # uses the cached GC.v.1 pull if present
    python scripts/build_corrected_gold.py --refetch  # re-download GC.v.1 (costs ~$0.70)
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))
try:
    from dotenv import load_dotenv
    load_dotenv(BACKEND / ".env")
except Exception:
    pass

RAW = BACKEND / "data" / "databento"
OUT = BACKEND / "data" / "databento_v2"
CACHE = OUT / "source"          # subfolder: not scanned as a dataset
V1_PATH = CACHE / "GC.v.1_1h.parquet"
SYMBOL = "CORRECTED_GOLD"


def _client():
    import databento as db
    key = os.environ.get("DATABENTO_API_KEY")
    if not key:
        sys.exit("DATABENTO_API_KEY not set in backend/.env")
    return db.Historical(key)


def roll_map(client, sym: str, start: str, end: str) -> list[dict]:
    """[{d0, d1, s}] contract periods for a continuous symbol (free metadata call)."""
    r = client.symbology.resolve(dataset="GLBX.MDP3", symbols=[sym], stype_in="continuous",
                                 stype_out="instrument_id", start_date=start, end_date=end)
    return r["result"][sym]


def fetch_v1(start: datetime, end: datetime) -> pd.DataFrame:
    from services.brokers import databento
    v1 = databento.download("GC.v.1", start, end, "1h")
    CACHE.mkdir(parents=True, exist_ok=True)
    v1.to_parquet(V1_PATH, index=False)
    return v1


def build(refetch: bool = False) -> None:
    raw1h = pd.read_parquet(RAW / "GC_1h.parquet")
    t_first = datetime.fromtimestamp(int(raw1h.time.min()), tz=timezone.utc)
    t_last = datetime.fromtimestamp(int(raw1h.time.max()), tz=timezone.utc)
    start, end = t_first.strftime("%Y-%m-%d"), (t_last + pd.Timedelta(days=1)).strftime("%Y-%m-%d")

    v1 = pd.read_parquet(V1_PATH) if (V1_PATH.exists() and not refetch) else \
        fetch_v1(t_first, t_last + pd.Timedelta(days=1))
    v1 = v1.sort_values("time").reset_index(drop=True)

    client = _client()
    m0 = roll_map(client, "GC.v.0", start, end)
    m1 = roll_map(client, "GC.v.1", start, end)

    def v1_contract_on(day: str):
        for p in m1:
            if p["d0"] <= day < p["d1"]:
                return p["s"]
        return None

    rolls = []   # (switch_ts, spread)
    bad = 0
    for prev, nxt in zip(m0[:-1], m0[1:]):
        switch = int(pd.Timestamp(nxt["d0"], tz="UTC").timestamp())
        pre = raw1h[raw1h.time < switch]
        if pre.empty:
            continue
        t_pre = int(pre.time.iloc[-1])
        day_pre = pd.Timestamp(t_pre, unit="s").strftime("%Y-%m-%d")
        # v.1 on the pre-roll day must be the contract v.0 switches to
        if v1_contract_on(day_pre) != nxt["s"]:
            bad += 1
        cand = v1[(v1.time <= t_pre) & (v1.time > t_pre - 6 * 3600)]
        if cand.empty:
            raise SystemExit(f"no GC.v.1 bar near {pd.Timestamp(t_pre, unit='s')}")
        spread = float(cand.close.iloc[-1]) - float(pre.close.iloc[-1])
        rolls.append((switch, spread))
    print(f"rolls: {len(rolls)}  |  v.1 = next front on {len(rolls) - bad}/{len(rolls)}  |  "
          f"spread median {np.median([s for _, s in rolls]):+.2f} $/oz, total {sum(s for _, s in rolls):+.2f}")

    OUT.mkdir(parents=True, exist_ok=True)
    for tf in ("15m", "1h"):
        d = pd.read_parquet(RAW / f"GC_{tf}.parquet").sort_values("time").reset_index(drop=True)
        t = d.time.to_numpy()
        off = np.zeros(len(d))
        for switch, spread in rolls:
            off[t < switch] += spread
        a = d.copy()
        for c in ("open", "high", "low", "close"):
            a[c] = d[c] + off
        # check: gap across each roll before vs after
        idx = [int(np.searchsorted(t, s)) for s, _ in rolls if 0 < np.searchsorted(t, s) < len(d)]
        g_raw = np.abs(d.open.to_numpy()[idx] / d.close.to_numpy()[np.array(idx) - 1] - 1) * 100
        g_adj = np.abs(a.open.to_numpy()[idx] / a.close.to_numpy()[np.array(idx) - 1] - 1) * 100
        a.to_parquet(OUT / f"{SYMBOL}_{tf}.parquet", index=False)
        print(f"{tf}: {len(a):,} bars -> {OUT / f'{SYMBOL}_{tf}.parquet'}  |  gap at the roll bars: "
              f"median {np.median(g_raw):.3f}% raw -> {np.median(g_adj):.3f}% corrected "
              f"(max {g_raw.max():.2f}% -> {g_adj.max():.2f}%)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--refetch", action="store_true", help="re-download GC.v.1 (paid)")
    build(ap.parse_args().refetch)
