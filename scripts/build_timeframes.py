"""
Build bigger candles (1h, 4h, ...) from the 15m files already saved, without downloading.

Each new candle merges the smaller ones inside it: first open, highest high, lowest low, last close,
volumes added up. That is how the exchange builds its own 1h/4h candles, so they come out the same.

Built files are MARKED so they never mix with downloaded ones:
  * they go in their own folder, named after where they came from:
        data/binance/BTCUSDT_15m.parquet  ->  data/binance_from15m/BTCUSDT_1h.parquet
    so a real downloaded data/binance/BTCUSDT_1h.parquet can sit next to it. The app lists the built
    one as "BTCUSDT · binance_from15m" whenever both exist.
  * each file carries a "quantlab.built_from" note inside it (source file, base timeframe, build time,
    last source bar) — read it with built_info(path).

Rules:
  * An hour with a missing 15m candle (exchange down) is still built from what traded, the way the
    exchange does it. Only the newest candle is dropped when it isn't finished yet.
  * Renamed coins keep their full joined history (RENDERUSDT = RNDR + RENDER), unlike a fresh download.
  * Built files don't update themselves: re-run this after re-downloading the 15m data.
  * The source folder's asset catalog (data/assets/<source>.json) is copied for the new folder, so
    contract sizes etc. carry over.

    python scripts/build_timeframes.py                          # every binance coin -> 1h and 4h
    python scripts/build_timeframes.py --to 1h                  # only 1h
    python scripts/build_timeframes.py --symbols BTCUSDT ETHUSDT
    python scripts/build_timeframes.py --source binance_perp     # -> data/binance_perp_from15m/
    python scripts/build_timeframes.py --base 5m --to 30m 1h     # -> data/binance_from5m/
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
DATA = BACKEND / "data"
sys.path.insert(0, str(BACKEND))
from config import TIMEFRAME_SECONDS  # noqa: E402

META_KEY = b"quantlab.built_from"
DAY = 86_400


def build(df: pd.DataFrame, base_sec: int, target_sec: int) -> pd.DataFrame:
    """Merge base candles into target candles. Candles start on UTC boundaries (4h = 00/04/08..)."""
    start = df["time"] // target_sec * target_sec
    g = df.groupby(start, sort=True)
    out = pd.DataFrame({
        "open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
        "close": g["close"].last(), "volume": g["volume"].sum(),
    }).rename_axis("time").reset_index()
    # The newest candle is unfinished when the source stops before its last base candle.
    if len(out) and df["time"].iloc[-1] < out["time"].iloc[-1] + target_sec - base_sec:
        out = out.iloc[:-1]
    out["time"] = out["time"].astype("int64")
    return out[["time", "open", "high", "low", "close", "volume"]].reset_index(drop=True)


def write_marked(out: pd.DataFrame, path: Path, note: dict) -> None:
    table = pa.Table.from_pandas(out, preserve_index=False)
    meta = dict(table.schema.metadata or {})
    meta[META_KEY] = json.dumps(note).encode()
    tmp = path.with_suffix(".parquet.tmp")
    pq.write_table(table.replace_schema_metadata(meta), tmp)
    tmp.replace(path)                       # never leave a half-written file the app could list


def built_info(path) -> dict | None:
    """The build note inside a file, or None for a downloaded one."""
    raw = (pq.read_schema(path).metadata or {}).get(META_KEY)
    return json.loads(raw) if raw else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="binance", help="data/<source>/ folder to read (default binance)")
    ap.add_argument("--base", default="15m", help="timeframe to build from (default 15m)")
    ap.add_argument("--to", nargs="+", default=["1h", "4h"], help="timeframes to build (default 1h 4h)")
    ap.add_argument("--symbols", nargs="+", help="only these symbols (default: every <base> file)")
    a = ap.parse_args(argv)

    if a.base not in TIMEFRAME_SECONDS:
        sys.exit(f"unknown base timeframe {a.base}")
    base_sec = TIMEFRAME_SECONDS[a.base]
    for tf in a.to:
        sec = TIMEFRAME_SECONDS.get(tf)
        if not sec or sec <= base_sec or sec % base_sec or DAY % sec:
            sys.exit(f"can't build {tf} from {a.base}: it must be a bigger multiple of {a.base} "
                     f"that fits evenly in a day")

    src_dir = DATA / a.source
    if not src_dir.is_dir():
        sys.exit(f"no folder {src_dir}")
    dest_name = f"{a.source}_from{a.base}"
    dest_dir = DATA / dest_name
    dest_dir.mkdir(exist_ok=True)

    catalog = DATA / "assets" / f"{a.source}.json"
    if catalog.exists():
        shutil.copyfile(catalog, DATA / "assets" / f"{dest_name}.json")

    files = sorted(src_dir.glob(f"*_{a.base}.parquet"))
    if a.symbols:
        want = {s.upper() for s in a.symbols}
        files = [f for f in files if f.stem.rsplit("_", 1)[0].upper() in want]
        missing = want - {f.stem.rsplit("_", 1)[0].upper() for f in files}
        if missing:
            print(f"no {a.base} file for: {', '.join(sorted(missing))}")
    if not files:
        sys.exit(f"nothing to build in {src_dir}")

    t0, made, failed = time.time(), 0, []
    built_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for i, f in enumerate(files, 1):
        symbol = f.stem.rsplit("_", 1)[0]
        try:
            df = pd.read_parquet(f).sort_values("time").drop_duplicates("time").reset_index(drop=True)
            if df.empty:
                raise ValueError("empty source file")
            parts = []
            for tf in a.to:
                out = build(df, base_sec, TIMEFRAME_SECONDS[tf])
                if out.empty:
                    parts.append(f"{tf} skipped (too short)")
                    continue
                note = {"source": f"{a.source}/{f.name}", "base_timeframe": a.base, "timeframe": tf,
                        "built_at": built_at, "source_last_time": int(df["time"].iloc[-1])}
                write_marked(out, dest_dir / f"{symbol}_{tf}.parquet", note)
                parts.append(f"{tf} {len(out):,} candles")
                made += 1
            print(f"[{i}/{len(files)}] {symbol}: " + ", ".join(parts))
        except Exception as e:                          # one bad file shouldn't stop the batch
            failed.append(symbol)
            print(f"[{i}/{len(files)}] {symbol}: FAILED - {e}")

    print(f"\nBuilt {made:,} files in {time.time() - t0:.0f}s -> {dest_dir}")
    if failed:
        print(f"Failed ({len(failed)}): {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
