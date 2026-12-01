import { useEffect, useMemo, useState } from "react";
import TradingChart from "../TradingChart.jsx";
import { getPortfolioChartData } from "../../services/api.js";
import { tradesToMarkers } from "../../services/chartMarkers.js";
import { fmtInt, fmtNum, fmtPct, fmtDateLong } from "../../services/format.js";

/**
 * "Trades on chart" — the price with every trade on it, for Walk Forward and Analytics.
 *
 * Candles are fetched lazily from /backtest/chart-data for just the span the run covers.
 * Walk-forward runs also get their test windows drawn as bands ("W3 · 4 trades") and a
 * window picker. Strategy lines (VWMA etc.) are left OFF for walk-forward: each window
 * picked its own settings, so one set of lines would be wrong for most of the chart.
 *
 * The timing strip answers "how much does it actually trade?": trades per month, share
 * of time holding a position, median hold, and the longest stretch with no position.
 */

const TF_SECONDS = {
  "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
  "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400,
};
const DAY = 86400;

// How a strategy spends its time. Overlapping trades (stacked adds) count as one
// stretch "in a position", so pyramiding doesn't inflate the in-market share.
export function tradeTiming(trades, spanStart, spanEnd) {
  const iv = (trades || [])
    .filter((t) => t.entry_time != null && t.exit_time != null)
    .map((t) => [Math.max(spanStart, t.entry_time), Math.min(spanEnd, Math.max(t.entry_time, t.exit_time))])
    .sort((a, b) => a[0] - b[0]);
  const span = Math.max(1, spanEnd - spanStart);

  const merged = [];
  for (const [s, e] of iv) {
    const last = merged[merged.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e);
    else merged.push([s, e]);
  }
  let inMarket = 0;
  let prev = spanStart;
  let quietest = { len: 0, from: spanStart, to: spanEnd };
  for (const [s, e] of merged) {
    if (s - prev > quietest.len) quietest = { len: s - prev, from: prev, to: s };
    inMarket += e - s;
    prev = Math.max(prev, e);
  }
  if (spanEnd - prev > quietest.len) quietest = { len: spanEnd - prev, from: prev, to: spanEnd };

  const holds = iv.map(([s, e]) => e - s).sort((a, b) => a - b);
  const m = holds.length;
  const medianHold = !m ? null : m % 2 ? holds[(m - 1) / 2] : (holds[m / 2 - 1] + holds[m / 2]) / 2;

  return {
    n: iv.length,
    perMonth: iv.length / (span / (30.44 * DAY)),
    inMarketPct: (100 * inMarket) / span,
    medianHold,
    quietest,
  };
}

function fmtSpan(sec) {
  if (sec == null) return "—";
  return sec < 2 * DAY ? `${fmtNum(sec / 3600)} h` : `${fmtNum(sec / DAY)} days`;
}

function Stat({ label, value, sub }) {
  return (
    <div className="flex flex-col">
      <span className="text-[10px] uppercase tracking-wider text-muted">{label}</span>
      <span className="font-mono text-sm text-text">{value}</span>
      {sub && <span className="text-[10px] text-muted">{sub}</span>}
    </div>
  );
}

const minOf = (xs) => xs.reduce((a, b) => (b < a ? b : a), Infinity);
const maxOf = (xs) => xs.reduce((a, b) => (b > a ? b : a), -Infinity);

export default function TradesOnChart({
  strategyId, symbol, timeframe, broker, params, trades, windows, startTime, endTime,
}) {
  const isWF = Array.isArray(windows) && windows.length > 0;
  const tfSec = TF_SECONDS[timeframe] || 900;
  const tradeList = useMemo(() => trades || [], [trades]);

  // What the run covers: walk-forward = first test window → last; otherwise the
  // run's own dates, falling back to the first entry / last exit.
  const span = useMemo(() => {
    if (isWF) return { from: windows[0].oos_start, to: windows[windows.length - 1].oos_end };
    const from = startTime ?? (tradeList.length ? minOf(tradeList.map((t) => t.entry_time)) : null);
    const to = endTime ?? (tradeList.length ? maxOf(tradeList.map((t) => t.exit_time)) : null);
    return from != null && to != null && to > from ? { from, to } : null;
  }, [isWF, windows, startTime, endTime, tradeList]);

  const [state, setState] = useState({ loading: false, data: null, error: null });
  const fetchKey = span ? `${strategyId}|${symbol}|${timeframe}|${broker || ""}|${span.from}|${span.to}` : null;
  useEffect(() => {
    if (!fetchKey) return;
    let alive = true;
    setState({ loading: true, data: null, error: null });
    const pad = 20 * tfSec;   // a few candles either side so the first/last trade isn't on the edge
    getPortfolioChartData({
      strategies: [{
        strategy_id: strategyId, symbol, timeframe, params: params || {},
        broker: broker || undefined, priority: 1,
      }],
      start_time: span.from - pad,
      end_time: span.to + pad,
    })
      .then((d) => { if (alive) setState({ loading: false, data: d, error: null }); })
      .catch((e) => {
        if (alive) setState({ loading: false, data: null, error: e?.response?.data?.error || e.message || "Failed to load candles" });
      });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetchKey]);

  const staticData = useMemo(() => {
    const d = state.data;
    if (!d) return null;
    const key = d.dataset_key_by_strategy?.[strategyId];
    const candles = key ? d.candles_by_dataset?.[key] : null;
    if (!candles?.length) return null;
    return {
      candles,
      overlaysByStrategy: isWF ? {} : { [strategyId]: d.overlays_by_strategy?.[strategyId] || [] },
      markersByStrategy: { [strategyId]: tradesToMarkers(tradeList) },
    };
  }, [state.data, strategyId, tradeList, isWF]);

  const regimeSegments = state.data?.regime_segments_by_strategy?.[strategyId] || null;

  const bands = useMemo(() => {
    if (!isWF) return null;
    return windows.map((w) => {
      const n = tradeList.filter((t) => t.entry_time >= w.oos_start && t.entry_time <= w.oos_end).length;
      return { start: w.oos_start, end: w.oos_end, label: `W${w.window_idx} · ${fmtInt(n)} trade${n === 1 ? "" : "s"}` };
    });
  }, [isWF, windows, tradeList]);

  // "all" or a window_idx (as a string, straight from the <select>).
  const [focus, setFocus] = useState("all");
  useEffect(() => { setFocus("all"); }, [fetchKey]);
  const focusWindow = isWF && focus !== "all" ? windows.find((w) => String(w.window_idx) === focus) : null;
  // Keyed on plain numbers so a parent re-render never resets the user's zoom.
  const vFrom = focusWindow ? focusWindow.oos_start : span?.from;
  const vTo = focusWindow ? focusWindow.oos_end : span?.to;
  const visibleRange = useMemo(
    () => (vFrom != null && vTo != null ? { from: vFrom, to: vTo } : null),
    [vFrom, vTo],
  );

  const timing = useMemo(() => {
    if (!visibleRange) return null;
    const inRange = tradeList.filter((t) => t.entry_time >= visibleRange.from && t.entry_time <= visibleRange.to);
    return tradeTiming(inRange, visibleRange.from, visibleRange.to);
  }, [tradeList, visibleRange]);

  // The settings the focused window picked — primitives only (sessions/sides objects skipped).
  const focusSettings = useMemo(() => {
    const bp = focusWindow?.best_params;
    if (!bp) return null;
    const parts = Object.entries(bp)
      .filter(([, v]) => typeof v === "number" || typeof v === "boolean" || typeof v === "string")
      .map(([k, v]) => `${k} ${typeof v === "number" ? (Number.isInteger(v) ? fmtInt(v) : fmtNum(v)) : String(v)}`);
    return parts.length ? parts.join(" · ") : null;
  }, [focusWindow]);

  if (!span) {
    return (
      <div className="rounded-xl border border-line bg-bg-panel/60 p-10 text-center text-muted text-sm">
        No trades to show for this run.
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="rounded-xl border border-line bg-bg-panel/60 px-4 py-3 flex flex-wrap items-end gap-x-8 gap-y-3">
        {isWF && (
          <div className="flex flex-col">
            <span className="text-[10px] uppercase tracking-wider text-muted">Show</span>
            <select
              value={focus}
              onChange={(e) => setFocus(e.target.value)}
              className="bg-bg-elev border border-line rounded-md px-2 py-1 text-xs text-text font-mono"
              aria-label="Which test window to show"
            >
              <option value="all">All {fmtInt(windows.length)} windows</option>
              {windows.map((w, i) => (
                <option key={w.window_idx} value={String(w.window_idx)}>
                  W{w.window_idx} · {fmtDateLong(w.oos_start)} – {fmtDateLong(w.oos_end)} · {bands[i].label.split(" · ")[1]}
                </option>
              ))}
            </select>
          </div>
        )}
        {timing && (
          <>
            <Stat label="Trades" value={fmtInt(timing.n)} sub={`${fmtNum(timing.perMonth)} per month`} />
            <Stat label="Holding a position" value={fmtPct(timing.inMarketPct, false)} sub="of the time" />
            <Stat label="Median hold" value={fmtSpan(timing.medianHold)} />
            <Stat
              label="Longest wait, no position"
              value={fmtSpan(timing.quietest.len)}
              sub={`${fmtDateLong(timing.quietest.from)} – ${fmtDateLong(timing.quietest.to)}`}
            />
          </>
        )}
      </div>

      {focusSettings && (
        <div className="text-[11px] text-muted font-mono px-1">
          Settings W{focusWindow.window_idx} picked: <span className="text-text">{focusSettings}</span>
        </div>
      )}

      <div className="h-[560px] rounded-xl border border-line bg-bg-panel/60 overflow-hidden relative">
        {staticData ? (
          <TradingChart
            mode="backtest"
            symbol={symbol}
            timeframe={timeframe}
            broker={broker || undefined}
            staticData={staticData}
            regimeSegments={regimeSegments}
            windowBands={bands}
            visibleRange={visibleRange}
            minBarSpacing={0.01}
          />
        ) : (
          <div className="flex items-center justify-center h-full text-muted text-sm gap-2">
            {state.loading ? (
              <>
                <span className="w-3.5 h-3.5 rounded-full border-2 border-accent-blue border-t-transparent animate-spin" />
                Loading candles…
              </>
            ) : state.error ? (
              <span className="text-loss">{state.error}</span>
            ) : (
              "No candles for this run."
            )}
          </div>
        )}
      </div>

      <p className="text-[11px] text-muted px-1 leading-relaxed">
        Arrow up <span className="font-mono">L</span> = buy · arrow down <span className="font-mono">S</span> = short ·
        square <span className="font-mono">X</span> = exit · green = that trade made money, red = it lost.
        {isWF && " Shaded bands are the test windows; each one picked its own settings, so no strategy lines are drawn."}
        {" "}Scroll to zoom, drag to move. Use it to understand the strategy — a rule you think of here
        still has to be tested properly, not added because it would have skipped trades you can see.
      </p>
    </div>
  );
}
