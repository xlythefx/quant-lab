import { useEffect, useMemo, useRef, useState } from "react";
import Navbar from "../components/Navbar.jsx";
import { useLastResult } from "../services/lastResultStore.js";
import { fmtUsd, fmtNum, fmtPct, fmtInt, fmtTime, fmtDateLong } from "../services/format.js";
import { downloadTradesCsv } from "../services/exportTrades.js";
import { exportAnalyticsPdf } from "../services/exportAnalyticsPdf.js";
import { aiAnalyzeBacktestSection } from "../services/api.js";
import { KpiCard, KV, Section, InsightCard, TabBar } from "../components/analytics/primitives.jsx";
import CorrelationMatrix from "../components/analytics/CorrelationMatrix.jsx";
import TradesOnChart from "../components/analytics/TradesOnChart.jsx";
import HoldTimeSplit from "../components/analytics/HoldTimeSplit.jsx";

const DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function getKey() {
  // Hash like #analytics?key=vwma_reversion|BTCUSDT|15m
  const m = window.location.hash.match(/key=([^&]+)/);
  return m ? decodeURIComponent(m[1]) : null;
}

const TABS = [
  { id: "overview",     label: "Overview" },
  { id: "sessions",     label: "Sessions" },
  { id: "heatmap",      label: "Heatmap" },
  { id: "weekdays",     label: "Weekdays" },
  { id: "hours",        label: "Hours" },
  { id: "monthly",      label: "Monthly" },
  { id: "drawdown",     label: "Drawdown" },
  { id: "gaussian",     label: "Gaussian Fit" },
  { id: "ttest",        label: "T-Test" },
  { id: "tradequality", label: "Trade Quality" },
  { id: "advanced",     label: "Risk & Robustness" },
  { id: "trades",       label: "Trades" },
  { id: "chart",        label: "Trades on chart" },
  { id: "ai",           label: "AI Analysis" },
];

const PORTFOLIO_TAB = { id: "skipped", label: "Skipped Signals" };
const CORRELATION_TAB = { id: "correlation", label: "Correlation" };

export default function Analytics() {
  const [tab, setTab] = useState("overview");
  const [key, setKey] = useState(getKey());
  // Set of strategy ids currently included in the view. Default = all.
  const [selectedSids, setSelectedSids] = useState(() => new Set());
  useEffect(() => {
    const onHash = () => { setKey(getKey()); setTab("overview"); };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const rawResult = useLastResult(key);
  const isPortfolio = !!rawResult?.per_strategy;

  // Available strategy ids (from the portfolio result).
  const allSids = useMemo(() => {
    if (!isPortfolio) return [];
    return (rawResult.strategies || []).map((s) => s.strategy_id);
  }, [rawResult, isPortfolio]);

  // Initialise / reset the selection whenever the key (or strategy roster)
  // changes — default to "all included" so the page renders the same as
  // before by default.
  useEffect(() => {
    if (!isPortfolio) {
      setSelectedSids(new Set());
      return;
    }
    setSelectedSids(new Set(allSids));
  }, [key, isPortfolio, allSids.join("|")]);

  // Determine display mode from the selection.
  //   none:    no strategies selected → empty state.
  //   all:     every strategy selected → use raw portfolio aggregate.
  //   single:  exactly one selected → use per_strategy[sid].
  //   subset:  2+ selected but not all → SAME data as "all" (full aggregate
  //            KPIs/charts), but lists that have a strategy_id column
  //            (trades, skipped signals, per-strategy attribution) are
  //            filtered down to the selection. Pure visual hide — no
  //            recompute. Stats and analytics stay full-portfolio.
  const viewMode = useMemo(() => {
    if (!isPortfolio) return "single";
    if (selectedSids.size === 0) return "none";
    if (selectedSids.size === allSids.length) return "all";
    if (selectedSids.size === 1) return "single";
    return "subset";
  }, [isPortfolio, selectedSids, allSids.length]);

  // Build the single-result-shaped object that existing tab components consume.
  // For "all" + "subset" we hand them the full aggregate; the *tabs* with
  // per-row data (Trades, Skipped Signals, attribution) filter visibly.
  const result = useMemo(() => {
    if (!rawResult) return null;
    if (!isPortfolio) return rawResult;
    const firstSpec = rawResult.strategies?.[0] || {};

    if (viewMode === "none") return null;

    if (viewMode === "single") {
      const onlySid = [...selectedSids][0];
      const psd = rawResult.per_strategy?.[onlySid];
      if (!psd) return rawResult;
      return {
        strategy_id: onlySid,
        symbol: psd.spec?.symbol || firstSpec.symbol,
        timeframe: psd.spec?.timeframe || firstSpec.timeframe,
        broker: psd.spec?.broker || firstSpec.broker,
        risk_config: rawResult.risk_config,
        params: psd.spec?.params || {},
        // Full candles when a caller supplied them; otherwise the compact
        // ~400-point {time, close} benchmark series, which is all the
        // buy-and-hold comparison actually needs.
        candles: psd.candles?.length ? psd.candles : (psd.benchmark || []),
        overlays: psd.overlays || [],
        trades: psd.trades || [],
        equity: psd.equity || [],
        stats: psd.stats || {},
        analytics: psd.analytics || {},
      };
    }

    // viewMode === "all" or "subset" — both use the aggregate result.
    return {
      strategy_id: "Portfolio",
      symbol: firstSpec.symbol,
      timeframe: firstSpec.timeframe,
      risk_config: rawResult.risk_config,
      params: {},
      candles: [],
      overlays: [],
      trades: rawResult.trades || [],
      equity: rawResult.equity || [],
      stats: rawResult.stats || {},
      analytics: rawResult.analytics || {},
    };
  }, [rawResult, isPortfolio, viewMode, selectedSids]);

  // For tabs that filter visibly in subset mode.
  const isSubset = viewMode === "subset";
  const filteredTrades = useMemo(() => {
    if (!isSubset || !result?.trades) return result?.trades || [];
    return result.trades.filter((t) => selectedSids.has(t.strategy_id));
  }, [isSubset, result, selectedSids]);
  const filteredSkipped = useMemo(() => {
    if (!rawResult?.skipped_signals) return [];
    if (!isSubset) return rawResult.skipped_signals;
    return rawResult.skipped_signals.filter((sk) => selectedSids.has(sk.strategy_id));
  }, [rawResult, isSubset, selectedSids]);
  const filteredPerStrategy = useMemo(() => {
    if (!rawResult?.per_strategy) return null;
    if (!isSubset) return rawResult.per_strategy;
    const out = {};
    for (const sid of selectedSids) {
      if (rawResult.per_strategy[sid]) out[sid] = rawResult.per_strategy[sid];
    }
    return out;
  }, [rawResult, isSubset, selectedSids]);

  // Skipped Signals tab is portfolio-only. It's available in all/subset views
  // (we filter the skipped list by selection). Hidden in single-strategy view.
  const hasCorrelation = isPortfolio && !!rawResult?.correlation;
  const visibleTabs = useMemo(() => {
    const out = [...TABS];
    // Correlation is portfolio-global (it analyses strategy relationships, not
    // the filtered subset) — show it whenever the backend returned a block.
    if (hasCorrelation) out.splice(out.length - 1, 0, CORRELATION_TAB);
    // Skipped Signals is available in all/subset views (we filter the list).
    if (isPortfolio && (viewMode === "all" || viewMode === "subset")) {
      out.splice(out.length - 1, 0, PORTFOLIO_TAB);
    }
    return out;
  }, [isPortfolio, viewMode, hasCorrelation]);

  // If user changes selection away from a tab that no longer exists, fall back.
  useEffect(() => {
    if (tab === "skipped" && !(isPortfolio && (viewMode === "all" || viewMode === "subset"))) {
      setTab("overview");
    }
    if (tab === "correlation" && !hasCorrelation) {
      setTab("overview");
    }
  }, [tab, isPortfolio, viewMode, hasCorrelation]);

  // Helper actions for the selector. The view must always have at least one
  // strategy selected — otherwise the page goes blank. Unchecking the LAST
  // selected pill is a no-op; the "Show none" action is gone for the same reason.
  const toggleSid = (sid) => {
    setSelectedSids((prev) => {
      // Refuse to remove the last selection.
      if (prev.has(sid) && prev.size <= 1) return prev;
      const next = new Set(prev);
      if (next.has(sid)) next.delete(sid); else next.add(sid);
      return next;
    });
  };
  const selectAll = () => setSelectedSids(new Set(allSids));

  return (
    <div className="min-h-screen flex flex-col">
      <Navbar view="analytics" />

      <main className="flex-1 p-6 max-w-7xl w-full mx-auto space-y-5">
        <header className="flex items-end justify-between">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">
              {isPortfolio ? "Portfolio Analytics" : "Backtest Analytics"}
            </h1>
            {result && (
              <div className="text-xs text-muted font-mono mt-0.5">
                {result.strategy_id} · {result.symbol} · {result.timeframe}
              </div>
            )}
          </div>
          {result && (
            <button
              onClick={() => exportAnalyticsPdf(result)}
              className="shrink-0 px-3 py-1.5 text-xs rounded-md bg-bg-panel border border-line text-muted hover:text-text hover:border-accent-blue/50 transition whitespace-nowrap"
              title="Export full performance summary as PDF"
            >
              ⬇ Export PDF
            </button>
          )}
        </header>

        {!result && (
          <div className="rounded-xl border border-line bg-bg-panel/60 p-10 text-center text-muted">
            <div className="text-base text-text mb-1">No backtest result loaded</div>
            <div className="text-xs">Run a strategy on the Dashboard first.</div>
            <a href="#dashboardv2" className="inline-block mt-4 px-4 py-2 rounded-md bg-accent-grad text-white text-sm">
              Open Dashboard →
            </a>
          </div>
        )}

        {/* Portfolio view selector — only when a portfolio result is loaded. */}
        {rawResult && isPortfolio && (
          <PortfolioViewSelector
            result={rawResult}
            selectedSids={selectedSids}
            viewMode={viewMode}
            onToggle={toggleSid}
            onSelectAll={selectAll}
          />
        )}

        {/* Defensive: viewMode "none" should be unreachable since toggleSid
            refuses to remove the last selection — but keep a friendly fallback. */}
        {rawResult && isPortfolio && viewMode === "none" && (
          <div className="rounded-xl border border-line bg-bg-panel/60 p-10 text-center text-muted">
            <div className="text-base text-text mb-1">No strategies selected</div>
            <div className="text-xs">Tick at least one strategy above to see analytics.</div>
          </div>
        )}

        {/* Subset-mode hint: KPIs/charts stay full-portfolio; only lists filter. */}
        {isSubset && (
          <div className="rounded-md border border-accent-blue/30 bg-accent-blue/5 px-4 py-2 text-[11px] text-muted">
            Showing <span className="text-text">{selectedSids.size} of {allSids.length}</span> strategies.
            Trades, Skipped Signals, and the per-strategy attribution panel are filtered to your selection.
            KPIs and charts still reflect the <span className="text-text">full portfolio</span> — pick a single strategy to drill in, or tick all to clear the filter.
          </div>
        )}

        {result && (
          <>
            <TabBar tabs={visibleTabs} active={tab} onSelect={setTab} />

            {tab === "overview" && (
              <OverviewTab
                result={result}
                portfolioResult={isPortfolio && (viewMode === "all" || viewMode === "subset") ? rawResult : null}
                filteredPerStrategy={filteredPerStrategy}
              />
            )}
            {tab === "sessions"     && <SessionsTab     result={result} />}
            {tab === "heatmap"      && <HeatmapTab      result={result} />}
            {tab === "weekdays"     && <WeekdaysTab     result={result} trades={filteredTrades} />}
            {tab === "hours"        && <HoursTab        trades={filteredTrades} />}
            {tab === "monthly"      && <MonthlyTab      result={result} />}
            {tab === "drawdown"     && <DrawdownTab     result={result} />}
            {tab === "gaussian"     && <GaussianTab     result={result} />}
            {tab === "ttest"        && <TTestTab        result={result} />}
            {tab === "tradequality" && <TradeQualityTab result={result} />}
            {tab === "advanced"     && <AdvancedTab     result={result} />}
            {tab === "trades"       && (
              <TradesTab
                result={isSubset ? { ...result, trades: filteredTrades } : result}
              />
            )}
            {tab === "chart"        && (
              result.strategy_id === "Portfolio" ? (
                <div className="rounded-xl border border-line bg-bg-panel/60 p-10 text-center text-muted text-sm">
                  The chart needs one market — tick a single strategy above to see its trades.
                </div>
              ) : (
                <TradesOnChart
                  strategyId={result.strategy_id}
                  symbol={result.symbol}
                  timeframe={result.timeframe}
                  broker={result.broker}
                  params={result.params}
                  trades={isSubset ? filteredTrades : result.trades}
                  windows={result.windows}
                  startTime={result.equity?.[0]?.time}
                  endTime={result.equity?.[result.equity.length - 1]?.time}
                />
              )
            )}
            {tab === "skipped"      && (
              <SkippedSignalsTab
                result={{ skipped_signals: filteredSkipped }}
              />
            )}
            {tab === "correlation"  && (
              <CorrelationMatrix
                data={rawResult.correlation}
                strategies={rawResult.strategies}
              />
            )}
            {tab === "ai"           && <AITab            result={result} />}
          </>
        )}
      </main>
    </div>
  );
}

// ---------------------------------------------------------------------------
// PORTFOLIO VIEW SELECTOR — multi-select inclusion/exclusion of strategies.
// ---------------------------------------------------------------------------

function PortfolioViewSelector({
  result, selectedSids, viewMode, onToggle, onSelectAll,
}) {
  const strategies = result?.strategies || [];
  const total = strategies.length;
  const n = selectedSids.size;
  // The view must always have at least 1 selection — unchecking the last
  // pill is a no-op (enforced in toggleSid). Mark that pill non-removable
  // so the disabled state is visible.
  const isLastSelected = (sid) => n === 1 && selectedSids.has(sid);

  let label;
  if (viewMode === "all")         label = `All ${total} strategies`;
  else if (viewMode === "single") label = "1 strategy";
  else                            label = `Subset · ${n} of ${total}`;

  return (
    <div className="rounded-xl border border-line bg-bg-panel/60 px-4 py-3 space-y-2">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div className="flex items-center gap-3">
          <span className="text-[10px] uppercase tracking-wider text-muted">View</span>
          <span className="text-xs text-text font-mono">{label}</span>
        </div>
        <div className="flex items-center gap-2 text-[11px]">
          <button onClick={onSelectAll}
                  className="px-2 py-1 rounded text-muted hover:text-text border border-line">
            Show all
          </button>
        </div>
      </div>

      <div className="flex items-center gap-2 flex-wrap">
        {strategies.map((s, i) => {
          const on   = selectedSids.has(s.strategy_id);
          const last = isLastSelected(s.strategy_id);
          return (
            <button
              key={s.strategy_id}
              onClick={() => onToggle(s.strategy_id)}
              disabled={last}
              className={`px-3 py-1.5 rounded-md text-xs font-medium border flex items-center gap-2 ${
                on
                  ? "bg-accent-grad text-white border-transparent"
                  : "bg-bg-panel/40 text-muted hover:text-text border-line"
              } ${last ? "cursor-not-allowed opacity-90" : ""}`}
              title={last
                ? "At least one strategy must stay selected"
                : on ? "Click to exclude" : "Click to include"}
            >
              <span className={`w-3 h-3 rounded-sm flex items-center justify-center text-[9px] ${
                on ? "bg-white/30 text-white" : "border border-line"
              }`}>
                {on ? "✓" : ""}
              </span>
              <span className="text-[10px] opacity-70">#{i + 1}</span>
              <span>{s.strategy_id}</span>
              <span className="text-[10px] opacity-60">· {s.symbol}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// SKIPPED SIGNALS TAB — portfolio-mode diagnostic for cash-constrained skips
// ---------------------------------------------------------------------------

function SkippedSignalsTab({ result }) {
  const skipped = result?.skipped_signals || [];
  const total = skipped.length;

  // Aggregate counterfactual P&L by strategy.
  const bySid = useMemo(() => {
    const map = {};
    for (const sk of skipped) {
      const e = map[sk.strategy_id] ||= { count: 0, cf_total: 0, cf_wins: 0, cf_losses: 0 };
      e.count++;
      if (sk.would_be_pnl != null) {
        e.cf_total += sk.would_be_pnl;
        if (sk.would_be_pnl > 0) e.cf_wins++;
        else if (sk.would_be_pnl < 0) e.cf_losses++;
      }
    }
    return map;
  }, [skipped]);

  const totalCf = Object.values(bySid).reduce((acc, v) => acc + v.cf_total, 0);

  if (total === 0) {
    return (
      <Section title="Skipped Signals" hint="Entries that were dropped because cash was insufficient">
        <div className="text-sm text-muted py-6 text-center">
          No skipped signals. Every strategy entry fit within the available cash pool.
        </div>
      </Section>
    );
  }

  return (
    <>
      <Section title="Skipped Signals" hint="Entries dropped because the shared cash pool was empty when this strategy's turn came (priority order)">
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <KpiCard title="Total skipped" value={fmtInt(total)} />
          <KpiCard title="Counterfactual P&L"
                   value={fmtUsd(totalCf)}
                   positive={totalCf >= 0}
                   sub="if cash had been available" />
          <KpiCard title="Would-be wins"
                   value={fmtInt(Object.values(bySid).reduce((a, v) => a + v.cf_wins, 0))}
                   positive />
          <KpiCard title="Would-be losses"
                   value={fmtInt(Object.values(bySid).reduce((a, v) => a + v.cf_losses, 0))}
                   positive={false} />
        </div>

        <div className="mt-4 rounded-lg border border-line/60 overflow-hidden">
          <div className="px-4 py-2 text-[10px] uppercase tracking-wider text-muted bg-bg-panel/40">
            By strategy
          </div>
          <table className="w-full text-xs font-mono">
            <thead className="text-muted border-b border-line/60">
              <tr>
                <th className="text-left px-3 py-2">Strategy</th>
                <th className="text-right px-3 py-2">Skipped</th>
                <th className="text-right px-3 py-2">CF P&L</th>
                <th className="text-right px-3 py-2">CF W/L</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(bySid).map(([sid, e]) => (
                <tr key={sid} className="border-b border-line/30 last:border-0">
                  <td className="px-3 py-2 text-text">{sid}</td>
                  <td className="px-3 py-2 text-right">{fmtInt(e.count)}</td>
                  <td className={`px-3 py-2 text-right ${e.cf_total >= 0 ? "text-profit" : "text-loss"}`}>
                    {fmtUsd(e.cf_total)}
                  </td>
                  <td className="px-3 py-2 text-right text-muted">
                    {e.cf_wins}W / {e.cf_losses}L
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Section>

      <Section title="Full skip log" hint={`${total} entries`}>
        <div className="overflow-x-auto rounded-lg border border-line/60">
          <table className="w-full text-xs font-mono">
            <thead className="text-muted bg-bg-panel/40 border-b border-line/60">
              <tr>
                <th className="text-left px-3 py-2">Time (UTC)</th>
                <th className="text-left px-3 py-2">Strategy</th>
                <th className="text-left px-3 py-2">Symbol</th>
                <th className="text-left px-3 py-2">Side</th>
                <th className="text-right px-3 py-2">Required $</th>
                <th className="text-right px-3 py-2">Available cash $</th>
                <th className="text-right px-3 py-2">Would-be P&L $</th>
              </tr>
            </thead>
            <tbody>
              {skipped.slice(0, 500).map((sk, i) => (
                <tr key={i} className="border-b border-line/20 last:border-0">
                  <td className="px-3 py-2">{fmtTime(sk.time)}</td>
                  <td className="px-3 py-2 text-text">{sk.strategy_id}</td>
                  <td className="px-3 py-2">{sk.symbol}</td>
                  <td className="px-3 py-2">{sk.side}</td>
                  <td className="px-3 py-2 text-right">{fmtUsd(sk.required_notional)}</td>
                  <td className="px-3 py-2 text-right">{fmtUsd(sk.available_cash)}</td>
                  <td className={`px-3 py-2 text-right ${
                    sk.would_be_pnl == null ? "text-muted"
                    : sk.would_be_pnl >= 0  ? "text-profit" : "text-loss"
                  }`}>
                    {sk.would_be_pnl == null ? "—" : fmtUsd(sk.would_be_pnl)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {skipped.length > 500 && (
            <div className="px-3 py-2 text-[11px] text-muted text-center bg-bg-panel/30">
              showing first 500 of {skipped.length}
            </div>
          )}
        </div>
      </Section>
    </>
  );
}

// ---------------------------------------------------------------------------
// OVERVIEW — mini chart helpers
// ---------------------------------------------------------------------------

function _sampleArr(arr, max) {
  if (!arr || arr.length <= max) return arr || [];
  const step = Math.ceil(arr.length / max);
  const out = [];
  for (let i = 0; i < arr.length; i += step) out.push(arr[i]);
  if (out[out.length - 1] !== arr[arr.length - 1]) out.push(arr[arr.length - 1]);
  return out;
}

function EquityVsBenchmarkChart({ equity, candles }) {
  const W = 900, H = 170;
  const pad = { l: 46, r: 14, t: 14, b: 24 };
  const iW = W - pad.l - pad.r;
  const iH = H - pad.t - pad.b;

  const eqPts = useMemo(() => _sampleArr(equity, 400).map(p => ({ t: p.time, v: p.value - 100 })), [equity]);
  const bhPts = useMemo(() => {
    const s = _sampleArr(candles, 400);
    const base = s[0]?.close ?? 1;
    return s.map(p => ({ t: p.time, v: (p.close / base - 1) * 100 }));
  }, [candles]);

  if (eqPts.length < 2 && bhPts.length < 2) return null;

  const allV = [...eqPts.map(p => p.v), ...bhPts.map(p => p.v)];
  const rawMin = Math.min(...allV), rawMax = Math.max(...allV);
  const vPad = (rawMax - rawMin) * 0.08 || 1;
  const yMin = rawMin - vPad, yMax = rawMax + vPad;
  const yRange = yMax - yMin;

  const allT = [...eqPts.map(p => p.t), ...bhPts.map(p => p.t)];
  const tMin = Math.min(...allT), tMax = Math.max(...allT);
  const tRange = tMax - tMin || 1;

  const xOf = t => (pad.l + ((t - tMin) / tRange) * iW).toFixed(1);
  const yOf = v => (pad.t + (1 - (v - yMin) / yRange) * iH).toFixed(1);
  const mkPath = pts => pts.map((p, i) => `${i ? "L" : "M"}${xOf(p.t)},${yOf(p.v)}`).join(" ");
  const fmtDate = ts => new Date(ts * 1000).toLocaleDateString("en-US", { month: "short", year: "numeric" });
  const fmtR = v => (v >= 0 ? "+" : "") + v.toFixed(1) + "%";

  const stratFinal = eqPts.at(-1)?.v ?? null;
  const bhFinal    = bhPts.at(-1)?.v ?? null;
  const zeroY      = yOf(0);
  const yTicks     = [...new Set([rawMin, 0, rawMax].map(v => Math.round(v / 5) * 5))];

  return (
    <div className="lg:col-span-3 rounded-xl border border-line bg-bg-panel/60 p-4">
      <div className="flex items-center justify-between mb-2">
        <div className="text-[10px] uppercase tracking-wider text-muted">Equity Return vs Buy &amp; Hold</div>
        <div className="flex gap-5 items-center text-[10px] font-mono">
          <span className="flex items-center gap-1.5">
            <span className="inline-block w-5 h-[2px] rounded" style={{ background: "rgba(96,165,250,0.9)" }} />
            <span className="text-muted">Strategy</span>
            {stratFinal != null && <span className={stratFinal >= 0 ? "text-profit" : "text-loss"}>{fmtR(stratFinal)}</span>}
          </span>
          <span className="flex items-center gap-1.5">
            <span className="inline-block w-5 h-[2px] rounded" style={{ background: "rgba(148,163,184,0.6)" }} />
            <span className="text-muted">Buy &amp; Hold</span>
            {bhFinal != null && <span className={bhFinal >= 0 ? "text-profit" : "text-loss"}>{fmtR(bhFinal)}</span>}
          </span>
        </div>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full block" style={{ height: H }}>
        {yMin < 0 && yMax > 0 && (
          <line x1={pad.l} x2={W - pad.r} y1={zeroY} y2={zeroY}
                stroke="rgba(255,255,255,0.12)" strokeWidth="1" strokeDasharray="4,3" />
        )}
        {yTicks.map((v, i) => (
          <text key={i} x={pad.l - 4} y={+yOf(v) + 3.5} textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">
            {fmtR(v)}
          </text>
        ))}
        {eqPts.length > 0 && <>
          <text x={pad.l} y={H - 4} textAnchor="start" fontSize="8" fill="rgba(150,150,170,0.7)">{fmtDate(eqPts[0].t)}</text>
          <text x={W - pad.r} y={H - 4} textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">{fmtDate(eqPts.at(-1).t)}</text>
        </>}
        {bhPts.length > 1 && <path d={mkPath(bhPts)} fill="none" stroke="rgba(148,163,184,0.55)" strokeWidth="1.5" />}
        {eqPts.length > 1 && <path d={mkPath(eqPts)} fill="none" stroke="rgba(96,165,250,0.9)" strokeWidth="1.5" />}
      </svg>
    </div>
  );
}

function DrawdownMiniChart({ equity }) {
  const W = 900, H = 100;
  const pad = { l: 46, r: 14, t: 10, b: 24 };
  const iW = W - pad.l - pad.r;
  const iH = H - pad.t - pad.b;

  const pts = useMemo(() => _sampleArr(equity, 400).map(p => ({ t: p.time, v: p.drawdown })), [equity]);
  if (pts.length < 2) return null;

  const yMin = Math.min(...pts.map(p => p.v)) * 1.12;
  const yMax = 0;
  const yRange = yMax - yMin || 1;
  const tMin = pts[0].t, tMax = pts.at(-1).t, tRange = tMax - tMin || 1;

  const xOf = t => (pad.l + ((t - tMin) / tRange) * iW).toFixed(1);
  const yOf = v => (pad.t + (1 - (v - yMin) / yRange) * iH).toFixed(1);
  const zeroY = yOf(0);
  const linePath = pts.map((p, i) => `${i ? "L" : "M"}${xOf(p.t)},${yOf(p.v)}`).join(" ");
  const areaPath = `M${xOf(pts[0].t)},${zeroY} ` + pts.map(p => `L${xOf(p.t)},${yOf(p.v)}`).join(" ") +
                   ` L${xOf(pts.at(-1).t)},${zeroY} Z`;
  const fmtDate = ts => new Date(ts * 1000).toLocaleDateString("en-US", { month: "short", year: "numeric" });

  return (
    <div className="lg:col-span-3 rounded-xl border border-line bg-bg-panel/60 p-4">
      <div className="text-[10px] uppercase tracking-wider text-muted mb-2">Drawdown Curve</div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full block" style={{ height: H }}>
        <line x1={pad.l} x2={W - pad.r} y1={zeroY} y2={zeroY} stroke="rgba(255,255,255,0.12)" strokeWidth="1" />
        {[yMin / 1.12, yMin / 2.24].map((v, i) => (
          <text key={i} x={pad.l - 4} y={+yOf(v) + 3.5} textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">
            {v.toFixed(1)}%
          </text>
        ))}
        <path d={areaPath} fill="rgba(239,68,68,0.1)" />
        <path d={linePath} fill="none" stroke="rgba(239,68,68,0.7)" strokeWidth="1.5" />
        <text x={pad.l} y={H - 4} textAnchor="start" fontSize="8" fill="rgba(150,150,170,0.7)">{fmtDate(pts[0].t)}</text>
        <text x={W - pad.r} y={H - 4} textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">{fmtDate(pts.at(-1).t)}</text>
      </svg>
    </div>
  );
}

function MonthlyMiniChart({ monthly }) {
  const W = 900, H = 110;
  const pad = { l: 56, r: 14, t: 10, b: 24 };
  const iW = W - pad.l - pad.r;
  const iH = H - pad.t - pad.b;

  if (!monthly || monthly.length < 2) return null;

  const vals = monthly.map(m => m.pnl_dollars);
  const absMax = Math.max(...vals.map(Math.abs)) * 1.1 || 1;
  const yMin = -absMax, yMax = absMax, yRange = yMax - yMin;
  const barW = Math.max(1, (iW / monthly.length) - 1);
  const xOf = i => (pad.l + (i / monthly.length) * iW).toFixed(1);
  const yZero = pad.t + (1 - (0 - yMin) / yRange) * iH;

  return (
    <div className="lg:col-span-3 rounded-xl border border-line bg-bg-panel/60 p-4">
      <div className="text-[10px] uppercase tracking-wider text-muted mb-2">Monthly P&amp;L</div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full block" style={{ height: H }}>
        <line x1={pad.l} x2={W - pad.r} y1={yZero.toFixed(1)} y2={yZero.toFixed(1)}
              stroke="rgba(255,255,255,0.12)" strokeWidth="1" />
        <text x={pad.l - 4} y={yZero + 3.5} textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">$0</text>
        <text x={pad.l - 4} y={pad.t + 7} textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">{fmtUsd(absMax)}</text>
        <text x={pad.l - 4} y={H - pad.b + 7} textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">{fmtUsd(-absMax)}</text>
        {monthly.map((m, i) => {
          const v = m.pnl_dollars;
          const yTop = pad.t + (1 - (Math.max(v, 0) - yMin) / yRange) * iH;
          const yBot = pad.t + (1 - (Math.min(v, 0) - yMin) / yRange) * iH;
          return (
            <rect key={i} x={xOf(i)} y={yTop.toFixed(1)} width={barW.toFixed(1)}
                  height={Math.max(1, yBot - yTop).toFixed(1)}
                  fill={v >= 0 ? "rgba(74,222,128,0.65)" : "rgba(239,68,68,0.65)"} />
          );
        })}
        <text x={pad.l} y={H - 4} textAnchor="start" fontSize="8" fill="rgba(150,150,170,0.7)">{monthly[0]?.month}</text>
        <text x={W - pad.r} y={H - 4} textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">{monthly.at(-1)?.month}</text>
      </svg>
    </div>
  );
}

// ---------------------------------------------------------------------------
// OVERVIEW
// ---------------------------------------------------------------------------

function OverviewTab({ result, portfolioResult, filteredPerStrategy }) {
  const s = result.stats;
  const a = result.analytics;
  const rc = result.risk_config;

  const dataYears = s.first_time && s.last_time
    ? (s.last_time - s.first_time) / (365.25 * 86400)
    : null;
  const fmtMonYear = ts => new Date(ts * 1000).toLocaleDateString("en-US", { month: "short", year: "numeric" });

  const candles = result.candles ?? [];
  const buyAndHoldPct = candles.length >= 2
    ? (candles[candles.length - 1].close / candles[0].close - 1) * 100
    : null;
  const recoveryFactor = s.max_drawdown_dollars && s.total_return_dollars != null
    ? s.total_return_dollars / Math.abs(s.max_drawdown_dollars)
    : null;
  const returnDdRatio = s.max_drawdown_pct && s.total_return_pct != null
    ? s.total_return_pct / Math.abs(s.max_drawdown_pct)
    : null;
  const avgTradesPerMonth = a.monthly_returns?.length > 0
    ? s.trades / a.monthly_returns.length
    : null;
  const totalCostDollars = (a.commission_dollars || 0) + (a.slippage_dollars || 0);
  const costDragPct = s.gross_profit ? (totalCostDollars / s.gross_profit) * 100 : null;

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">

      {/* ── Equity vs Buy & Hold comparison chart ─────────────────────── */}
      {(result.equity?.length > 1 || candles.length > 1) && (
        <EquityVsBenchmarkChart equity={result.equity ?? []} candles={candles} />
      )}

      {/* ── Return & efficiency cards ─────────────────────────────────── */}
      <KpiCard title="Final Equity"      value={fmtUsd(s.final_equity)} sub={`from ${fmtUsd(s.starting_capital)}`} />
      <KpiCard title="Total Return"      value={fmtPct(s.total_return_pct)} sub={fmtUsd(s.total_return_dollars)}
               positive={s.total_return_dollars >= 0} />
      <KpiCard title="Profit Factor"     value={s.profit_factor == null ? "∞" : fmtNum(s.profit_factor)} sub="gross profit / gross loss" />
      <KpiCard title="Sharpe (annualized)" value={fmtNum(s.sharpe)} sub="per-bar MTM equity returns" />
      <KpiCard title="Win Rate"          value={`${fmtNum(s.win_rate * 100)}%`}
               sub={`${fmtInt(s.wins)} W / ${fmtInt(s.losses)} L${s.breakeven > 0 ? ` / ${fmtInt(s.breakeven)} BE` : ""}`} />
      <KpiCard title="Trades"            value={fmtInt(s.trades)} sub={`avg ${fmtUsd(s.avg_pnl_dollars)}`} />

      {/* ── Risk cards ────────────────────────────────────────────────── */}
      <KpiCard title="Max Drawdown"      value={fmtPct(s.max_drawdown_pct_peak != null ? -Math.abs(s.max_drawdown_pct_peak) : s.max_drawdown_pct, false)}
               sub={`${fmtUsd(s.max_drawdown_dollars)} · peak-to-trough${s.max_drawdown_pct != null ? ` · ${fmtNum(Math.abs(s.max_drawdown_pct))}% of start capital` : ""}`}
               positive={false} />
      <KpiCard title="Max DD Duration"   value={fmtBarsDuration(a.max_drawdown_duration_bars, result.timeframe)} sub="time underwater" />
      <KpiCard title="Exposure"          value={`${fmtNum(a.exposure_pct)}%`} sub="bars in position" />

      {/* ── Drawdown curve ────────────────────────────────────────────── */}
      {result.equity?.length > 1 && <DrawdownMiniChart equity={result.equity} />}

      {/* ── Trade quality cards ───────────────────────────────────────── */}
      <KpiCard title="Best Trade"        value={a.best_trade ? fmtUsd(a.best_trade.pnl_dollars) : "—"}
               sub={a.best_trade ? `${a.best_trade.side} · ${fmtPct(a.best_trade.pnl_pct_equity ?? a.best_trade.pnl_pct)} of capital` : ""} positive />
      <KpiCard title="Worst Trade"       value={a.worst_trade ? fmtUsd(a.worst_trade.pnl_dollars) : "—"}
               sub={a.worst_trade ? `${a.worst_trade.side} · ${fmtPct(a.worst_trade.pnl_pct_equity ?? a.worst_trade.pnl_pct)} of capital` : ""} positive={false} />
      <KpiCard title="Streaks"           value={`${a.streaks.max_win_streak}W / ${a.streaks.max_loss_streak}L`} sub="max consecutive" />
      <KpiCard title="Gross Profit"      value={fmtUsd(s.gross_profit)} sub="sum of winning trades" positive />
      <KpiCard title="Gross Loss"        value={fmtUsd(-s.gross_loss)} sub="sum of losing trades" positive={false} />
      <KpiCard title="Commission"        value={fmtUsd(a.commission_dollars)} sub="total fees paid" />
      <KpiCard title="Slippage"          value={fmtUsd(a.slippage_dollars)} sub="total slippage paid" />
      <KpiCard title="Total Cost"        value={fmtUsd(totalCostDollars)}
               sub={costDragPct != null ? `${fmtNum(costDragPct)}% of gross profit` : "fees + slippage"}
               positive={false} />

      {/* ── Activity & context cards ──────────────────────────────────── */}
      <KpiCard title="Trading Days"      value={fmtInt(a.trading_days)} sub="days with at least 1 trade" />
      {dataYears != null && (
        <KpiCard title="Data Period" value={`${fmtNum(dataYears)} yrs`}
                 sub={`${fmtMonYear(s.first_time)} – ${fmtMonYear(s.last_time)}`} />
      )}
      {avgTradesPerMonth != null && (
        <KpiCard title="Avg Trades / Month" value={fmtNum(avgTradesPerMonth)} sub="trading frequency" />
      )}
      {recoveryFactor != null && (
        <KpiCard title="Recovery Factor" value={fmtNum(recoveryFactor)}
                 sub="net profit ÷ max drawdown" positive={recoveryFactor >= 1} />
      )}
      {returnDdRatio != null && (
        <KpiCard title="Return / DD Ratio" value={fmtNum(returnDdRatio)}
                 sub="return % ÷ max drawdown %" positive={returnDdRatio >= 1} />
      )}
      {buyAndHoldPct != null && (
        <KpiCard title="Buy &amp; Hold" value={fmtPct(buyAndHoldPct)}
                 sub="passive hold same period" positive={buyAndHoldPct >= 0} />
      )}

      {/* ── Monthly P&L bars ──────────────────────────────────────────── */}
      {a.monthly_returns?.length > 1 && <MonthlyMiniChart monthly={a.monthly_returns} />}

      <div className="lg:col-span-3 grid grid-cols-2 gap-4">
        <SidePanel title="Long" b={s.long} />
        <SidePanel title="Short" b={s.short} />
      </div>

      {portfolioResult && (
        <div className="lg:col-span-3">
          <PerStrategyAttribution
            portfolioResult={portfolioResult}
            filteredPerStrategy={filteredPerStrategy}
          />
        </div>
      )}

      <div className="lg:col-span-3 rounded-xl border border-line bg-bg-panel/40 p-4">
        <div className="text-xs uppercase tracking-wider text-muted mb-2">Risk config in effect for this run</div>
        <div className="grid grid-cols-5 gap-3 text-xs font-mono">
          <KV label="Capital"    value={fmtUsd(rc?.starting_capital)} />
          <KV label="Fee flat"   value={fmtUsd(rc?.fee_flat)} />
          <KV label="Fee %"      value={`${fmtNum(rc?.fee_pct)}%`} />
          <KV label="Slippage"   value={`${fmtNum(rc?.slippage_bps)} bps`} />
          <KV label="Pyramiding" value={fmtInt(rc?.pyramiding)} />
        </div>
        <div className="text-[11px] text-muted mt-2">
          risk_pct is per-strategy — see each strategy's params below.
        </div>
      </div>

      <div className="lg:col-span-3">
        <ParamsCard params={result.params} />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// PER-STRATEGY ATTRIBUTION — shown on Overview when in aggregate portfolio view
// ---------------------------------------------------------------------------

function PerStrategyAttribution({ portfolioResult, filteredPerStrategy }) {
  // Use the filter map when in subset view so hidden strategies drop out
  // of the attribution table. Fall back to the full per_strategy map.
  const perStrategy = filteredPerStrategy ?? portfolioResult?.per_strategy ?? {};
  // Share % is always relative to the FULL portfolio P&L — so a row's share
  // reads consistently regardless of which rows are filtered out.
  const aggTotal = portfolioResult?.stats?.total_return_dollars ?? 0;
  const entries = Object.entries(perStrategy);
  if (!entries.length) return null;

  return (
    <div className="rounded-xl border border-line bg-bg-panel/40 p-4">
      <div className="flex items-center justify-between mb-3">
        <div className="text-xs uppercase tracking-wider text-muted">Per-strategy attribution</div>
        <div className="text-[11px] text-muted">contributions to the shared cash pool</div>
      </div>
      <div className="overflow-x-auto rounded-lg border border-line/60">
        <table className="w-full text-xs font-mono">
          <thead className="text-muted bg-bg-panel/40 border-b border-line/60">
            <tr>
              <th className="text-left  px-3 py-2">Strategy</th>
              <th className="text-left  px-3 py-2">Symbol</th>
              <th className="text-right px-3 py-2">P&L $</th>
              <th className="text-right px-3 py-2">Share</th>
              <th className="text-right px-3 py-2">Trades</th>
              <th className="text-right px-3 py-2">Win%</th>
              <th className="text-right px-3 py-2">Sharpe</th>
              <th className="text-right px-3 py-2">Max DD%</th>
            </tr>
          </thead>
          <tbody>
            {entries.map(([sid, psd]) => {
              const pnl = psd.stats?.total_return_dollars ?? 0;
              const share = aggTotal !== 0 ? (pnl / aggTotal) * 100 : 0;
              return (
                <tr key={sid} className="border-b border-line/30 last:border-0">
                  <td className="px-3 py-2 text-text">{sid}</td>
                  <td className="px-3 py-2 text-muted">{psd.spec?.symbol || "—"}</td>
                  <td className={`px-3 py-2 text-right ${pnl >= 0 ? "text-profit" : "text-loss"}`}>
                    {fmtUsd(pnl)}
                  </td>
                  <td className="px-3 py-2 text-right text-muted">
                    {aggTotal !== 0 ? `${fmtNum(share)}%` : "—"}
                  </td>
                  <td className="px-3 py-2 text-right">{fmtInt(psd.stats?.trades)}</td>
                  <td className="px-3 py-2 text-right">
                    {psd.stats?.win_rate != null ? `${fmtNum(psd.stats.win_rate * 100)}%` : "—"}
                  </td>
                  <td className="px-3 py-2 text-right">{fmtNum(psd.stats?.sharpe)}</td>
                  <td className="px-3 py-2 text-right text-loss">
                    {psd.stats?.max_drawdown_pct != null ? `${fmtNum(psd.stats.max_drawdown_pct)}%` : "—"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function ParamsCard({ params }) {
  if (!params) return null;
  // Group by likely groups: scalars vs sessions vs sides.
  const scalars = [];
  let sessions = null, sides = null;
  for (const [k, v] of Object.entries(params)) {
    if (k === "sessions" && v && typeof v === "object") sessions = v;
    else if (k === "sides" && v && typeof v === "object") sides = v;
    else scalars.push([k, v]);
  }
  return (
    <div className="rounded-xl border border-line bg-bg-panel/40 p-4">
      <div className="text-xs uppercase tracking-wider text-muted mb-2">Parameters used</div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-xs font-mono">
        {scalars.map(([k, v]) => (
          <KV key={k} label={k} value={typeof v === "number" ? fmtNum(v) : String(v)} />
        ))}
      </div>
      {sessions && (
        <div className="mt-3">
          <div className="text-[10px] uppercase tracking-wider text-muted mb-1">Sessions</div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs font-mono">
            {Object.entries(sessions).map(([name, cfg]) => (
              <div key={name} className={`px-2 py-1 rounded border ${cfg?.enabled ? "border-accent-blue/40 bg-accent-blue/5 text-text" : "border-line bg-bg-elev/30 text-muted line-through"}`}>
                {name} · {cfg?.start}–{cfg?.end}
              </div>
            ))}
          </div>
        </div>
      )}
      {sides && (
        <div className="mt-3 flex gap-3 text-xs font-mono">
          <div className={`px-2 py-1 rounded border ${sides.long ? "border-profit/40 bg-profit/5 text-profit" : "border-line text-muted line-through"}`}>long</div>
          <div className={`px-2 py-1 rounded border ${sides.short ? "border-loss/40 bg-loss/5 text-loss" : "border-line text-muted line-through"}`}>short</div>
        </div>
      )}
    </div>
  );
}

function SidePanel({ title, b }) {
  const positive = (b?.pnl_dollars ?? 0) >= 0;
  return (
    <div className="rounded-xl border border-line bg-bg-panel/60 p-4">
      <div className="text-[10px] uppercase tracking-wider text-muted">{title} side</div>
      <div className="grid grid-cols-3 gap-3 mt-2 text-sm font-mono">
        <KV label="PnL"      value={fmtUsd(b?.pnl_dollars)} valueClass={positive ? "text-profit" : "text-loss"} />
        <KV label="Trades"   value={fmtInt(b?.trades)} />
        <KV label="Win rate" value={`${fmtNum((b?.win_rate ?? 0) * 100)}%`} />
        <KV label="Wins"     value={fmtInt(b?.wins)} />
        <KV label="Losses"   value={fmtInt(b?.losses)} />
        <KV label="Avg trade" value={fmtUsd(b?.avg_pnl_dollars)} />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// SESSIONS
// ---------------------------------------------------------------------------

function SessionsTab({ result }) {
  const rows = result.analytics.by_session || [];
  return (
    <div className="rounded-xl border border-line bg-bg-panel/60 overflow-hidden">
      <table className="w-full text-sm">
        <thead className="text-[10px] uppercase tracking-wider text-muted bg-bg-elev/40">
          <tr>
            <th className="text-left px-4 py-2">Session</th>
            <th className="text-right px-4 py-2">Trades</th>
            <th className="text-right px-4 py-2">Win%</th>
            <th className="text-right px-4 py-2">PnL</th>
            <th className="text-right px-4 py-2">Avg PnL</th>
            <th className="text-right px-4 py-2 border-l border-line/40">Long #</th>
            <th className="text-right px-4 py-2">Long PnL</th>
            <th className="text-right px-4 py-2 border-l border-line/40">Short #</th>
            <th className="text-right px-4 py-2">Short PnL</th>
          </tr>
        </thead>
        <tbody className="font-mono text-sm">
          {rows.length === 0 && (
            <tr><td colSpan={9} className="px-4 py-6 text-center text-muted">no trades</td></tr>
          )}
          {rows.map((r) => (
            <tr key={r.session} className="border-t border-line/40 hover:bg-bg-elev/30">
              <td className="px-4 py-2 text-text">{r.session}</td>
              <td className="px-4 py-2 text-right">{fmtInt(r.trades)}</td>
              <td className="px-4 py-2 text-right">{fmtNum(r.win_rate * 100)}%</td>
              <td className={`px-4 py-2 text-right ${r.pnl_dollars >= 0 ? "text-profit" : "text-loss"}`}>{fmtUsd(r.pnl_dollars)}</td>
              <td className="px-4 py-2 text-right">{fmtUsd(r.avg_pnl_dollars)}</td>
              <td className="px-4 py-2 text-right border-l border-line/40">{fmtInt(r.long_trades)}</td>
              <td className={`px-4 py-2 text-right ${r.long_pnl_dollars >= 0 ? "text-profit" : "text-loss"}`}>{fmtUsd(r.long_pnl_dollars)}</td>
              <td className="px-4 py-2 text-right border-l border-line/40">{fmtInt(r.short_trades)}</td>
              <td className={`px-4 py-2 text-right ${r.short_pnl_dollars >= 0 ? "text-profit" : "text-loss"}`}>{fmtUsd(r.short_pnl_dollars)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------------------
// HEATMAP — Hour-of-day × Day-of-week
// ---------------------------------------------------------------------------

function HeatmapTab({ result }) {
  const [metric, setMetric] = useState("pnl");
  const pnlGrid = result.analytics.heatmap.pnl || [];
  const cntGrid = result.analytics.heatmap.count || [];
  const heat = metric === "pnl" ? pnlGrid : cntGrid;

  let min = Infinity, max = -Infinity;
  for (const row of heat) for (const v of row) { if (v < min) min = v; if (v > max) max = v; }
  if (min === Infinity) { min = 0; max = 0; }

  // ---- Insights ----
  const insights = useMemo(() => {
    let bestCell = null, worstCell = null, busiestCell = null;
    let pnlByHour = Array(24).fill(0);
    let cntByHour = Array(24).fill(0);
    let pnlByDow  = Array(7).fill(0);
    let cntByDow  = Array(7).fill(0);
    for (let d = 0; d < 7; d++) {
      for (let h = 0; h < 24; h++) {
        const p = pnlGrid[d]?.[h] ?? 0;
        const c = cntGrid[d]?.[h] ?? 0;
        if (c > 0 && (bestCell  == null || p > bestCell.pnl))  bestCell  = { dow: d, hour: h, pnl: p, count: c };
        if (c > 0 && (worstCell == null || p < worstCell.pnl)) worstCell = { dow: d, hour: h, pnl: p, count: c };
        if (busiestCell == null || c > busiestCell.count)      busiestCell = { dow: d, hour: h, pnl: p, count: c };
        pnlByHour[h] += p; cntByHour[h] += c;
        pnlByDow[d]  += p; cntByDow[d]  += c;
      }
    }
    const argMax = (arr) => arr.reduce((b, v, i) => (v > arr[b] ? i : b), 0);
    const argMin = (arr) => arr.reduce((b, v, i) => (v < arr[b] ? i : b), 0);
    const bestHour  = argMax(pnlByHour);
    const worstHour = argMin(pnlByHour);
    const bestDow   = argMax(pnlByDow);
    const worstDow  = argMin(pnlByDow);
    const busyHour  = argMax(cntByHour);
    const busyDow   = argMax(cntByDow);
    return { bestCell, worstCell, busiestCell, bestHour, worstHour, bestDow, worstDow, busyHour, busyDow,
             pnlByHour, pnlByDow, cntByHour, cntByDow };
  }, [pnlGrid, cntGrid]);

  const colorOf = (v) => {
    if (metric === "pnl") {
      if (v === 0) return "rgba(255,255,255,0.03)";
      if (v > 0) {
        const a = Math.min(1, v / Math.max(1e-9, max));
        return `rgba(34,197,94,${0.15 + 0.55 * a})`;
      } else {
        const a = Math.min(1, v / Math.min(-1e-9, min));
        return `rgba(239,68,68,${0.15 + 0.55 * a})`;
      }
    }
    if (v === 0) return "rgba(255,255,255,0.03)";
    const a = Math.min(1, v / Math.max(1, max));
    return `rgba(59,130,246,${0.15 + 0.55 * a})`;
  };

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-3">
        <span className="text-xs uppercase tracking-wider text-muted">Metric</span>
        <div className="flex gap-1 p-1 rounded-lg border border-line bg-bg-panel">
          {["pnl", "count"].map((m) => (
            <button key={m} onClick={() => setMetric(m)}
              className={`px-3 py-1 text-xs rounded-md transition ${metric === m ? "bg-accent-grad text-white" : "text-muted hover:text-text"}`}>
              {m === "pnl" ? "PnL ($)" : "Trade count"}
            </button>
          ))}
        </div>
      </div>

      <InsightCard rows={[
        insights.bestCell  && [`Best slot`,    `${DOW[insights.bestCell.dow]} ${insights.bestCell.hour}:00 UTC`,
                               `${fmtUsd(insights.bestCell.pnl)} on ${fmtInt(insights.bestCell.count)} trades`, "profit"],
        insights.worstCell && [`Worst slot`,   `${DOW[insights.worstCell.dow]} ${insights.worstCell.hour}:00 UTC`,
                               `${fmtUsd(insights.worstCell.pnl)} on ${fmtInt(insights.worstCell.count)} trades`, "loss"],
        insights.busiestCell && [`Busiest slot`, `${DOW[insights.busiestCell.dow]} ${insights.busiestCell.hour}:00 UTC`,
                                 `${fmtInt(insights.busiestCell.count)} trades · ${fmtUsd(insights.busiestCell.pnl)}`, "neutral"],
        [`Best hour overall`,  `${insights.bestHour}:00`,  fmtUsd(insights.pnlByHour[insights.bestHour]),  "profit"],
        [`Worst hour overall`, `${insights.worstHour}:00`, fmtUsd(insights.pnlByHour[insights.worstHour]), "loss"],
        [`Best weekday`,       DOW[insights.bestDow],      fmtUsd(insights.pnlByDow[insights.bestDow]),    "profit"],
        [`Worst weekday`,      DOW[insights.worstDow],     fmtUsd(insights.pnlByDow[insights.worstDow]),   "loss"],
        [`Busiest weekday`,    DOW[insights.busyDow],      `${fmtInt(insights.cntByDow[insights.busyDow])} trades`, "neutral"],
      ].filter(Boolean)} />

      <div className="rounded-xl border border-line bg-bg-panel/60 p-4 overflow-x-auto">
        <div className="text-[10px] uppercase tracking-wider text-muted mb-2">
          Hour of Day (UTC) × Day of Week — {metric === "pnl" ? "PnL in $" : "trade count"}
        </div>
        <table className="text-[11px] font-mono border-separate border-spacing-0.5">
          <thead>
            <tr>
              <th className="px-2 py-1 text-muted text-right"></th>
              {Array.from({ length: 24 }, (_, h) => (
                <th key={h} className="px-1 text-muted text-center w-8">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {DOW.map((dow, di) => (
              <tr key={dow}>
                <td className="px-2 text-muted text-right pr-2">{dow}</td>
                {Array.from({ length: 24 }, (_, h) => {
                  const v = heat[di]?.[h] ?? 0;
                  return (
                    <td key={h} className="w-8 h-8 text-center"
                        style={{ background: colorOf(v) }}
                        title={`${dow} ${h}:00 — ${metric === "pnl" ? fmtUsd(v) : fmtInt(v)}`}>
                      {v !== 0 && (
                        <span className="text-[9px] text-text/80">
                          {metric === "pnl" ? (Math.abs(v) >= 1000 ? `${Math.round(v/1000)}k` : Math.round(v)) : v}
                        </span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// WEEKDAYS — per-day performance, ranked on % per trade (sizing-independent)
// ---------------------------------------------------------------------------

// Net % return of one trade: the price move (slippage already in the fills)
// minus fees as a % of the position's value. Unlike pnl_dollars this does not
// grow with the account, so early and late years weigh the same.
function _netPct(t) {
  const notional = (t.units || 0) * (t.entry_price || 0);
  const feePct = notional > 0 ? ((t.fees || 0) / notional) * 100 : 0;
  return (t.pnl_pct ?? 0) - feePct;
}

function _dayVerdict(n, tStat) {
  if (n === 0) return { label: "No trades", cls: "text-muted" };
  if (n < 30 || tStat == null) return { label: "Too few trades", cls: "text-muted" };
  if (tStat >= 2) return { label: "Likely good", cls: "text-profit" };
  if (tStat <= -2) return { label: "Likely bad", cls: "text-loss" };
  if (Math.abs(tStat) >= 1) return { label: "Weak", cls: "text-text" };
  return { label: "Noise", cls: "text-muted" };
}

function WeekdaysTab({ result, trades }) {
  const rows = useMemo(() => {
    const days = DOW.map((name) => ({ name, rets: [], usd: 0, years: {} }));
    for (const t of trades || []) {
      if (t.entry_time == null) continue;
      const dt = new Date(t.entry_time * 1000);
      const day = days[(dt.getUTCDay() + 6) % 7];   // JS Sun=0 → Mon=0
      const r = _netPct(t);
      day.rets.push(r);
      day.usd += t.pnl_dollars ?? 0;
      const yr = dt.getUTCFullYear();
      day.years[yr] = (day.years[yr] ?? 0) + r;
    }
    return days.map((d) => {
      const n = d.rets.length;
      const mean = n ? d.rets.reduce((a, b) => a + b, 0) / n : null;
      let tStat = null;
      if (n >= 2) {
        const sd = Math.sqrt(d.rets.reduce((a, r) => a + (r - mean) ** 2, 0) / (n - 1));
        tStat = sd > 0 ? mean / (sd / Math.sqrt(n)) : null;
      }
      const gp = d.rets.filter((r) => r > 0).reduce((a, b) => a + b, 0);
      const gl = -d.rets.filter((r) => r < 0).reduce((a, b) => a + b, 0);
      const yrVals = Object.values(d.years);
      return {
        name: d.name, n, mean, tStat,
        winRate: n ? (d.rets.filter((r) => r > 0).length / n) * 100 : null,
        pf: gl > 0 ? gp / gl : null,
        usd: d.usd,
        greenYears: yrVals.filter((v) => v > 0).length,
        totalYears: yrVals.length,
        verdict: _dayVerdict(n, tStat),
      };
    });
  }, [trades]);

  const traded = rows.filter((r) => r.n > 0);
  const best = traded.length ? traded.reduce((b, r) => (r.mean > b.mean ? r : b)) : null;
  const worst = traded.length ? traded.reduce((b, r) => (r.mean < b.mean ? r : b)) : null;
  const solid = rows.filter((r) => r.n >= 30 && r.tStat != null && Math.abs(r.tStat) >= 2);
  const maxAbs = Math.max(1e-9, ...traded.map((r) => Math.abs(r.mean)));
  // Either the single "Skip weekends" switch, or per-weekday switches with Sat + Sun off.
  const weekendsOff = result.params?.skip_weekends === true ||
    (result.params?.trade_sat === false && result.params?.trade_sun === false);

  if (!traded.length) {
    return <div className="rounded-xl border border-line bg-bg-panel/60 p-10 text-center text-muted">no trades</div>;
  }

  return (
    <div className="space-y-3">
      <InsightCard rows={[
        [`Best day`,  best.name,  `${fmtPct(best.mean)} per trade · ${fmtInt(best.n)} trades`,
         best.mean >= 0 ? "profit" : "loss"],
        [`Worst day`, worst.name, `${fmtPct(worst.mean)} per trade · ${fmtInt(worst.n)} trades`,
         worst.mean >= 0 ? "profit" : "loss"],
        [`Days that look real`, `${solid.length} of ${traded.length}`,
         solid.length ? solid.map((r) => r.name).join(", ") : "the rest could be luck", "neutral"],
        [`Grouped by`, "UTC day the trade opened", "", "neutral"],
      ]} />

      {weekendsOff && (
        <div className="rounded-md border border-accent-blue/30 bg-accent-blue/5 px-4 py-2 text-[11px] text-muted">
          Weekends are switched off in this run's settings, so Sat and Sun are empty.
          Turn <span className="text-text">Skip weekends</span> off (or the Saturday / Sunday
          switches on) and rerun to compare them.
        </div>
      )}

      <div className="rounded-xl border border-line bg-bg-panel/60 overflow-x-auto">
        <div className="px-4 py-2 text-[10px] uppercase tracking-wider text-muted border-b border-line">
          Performance by weekday
        </div>
        <table className="w-full text-xs font-mono">
          <thead>
            <tr className="text-muted text-[10px] border-b border-line">
              <th className="px-4 py-2 text-left font-normal">Day</th>
              <th className="px-4 py-2 text-right font-normal">Trades</th>
              <th className="px-4 py-2 text-right font-normal">Win rate</th>
              <th className="px-4 py-2 text-left font-normal w-1/4"
                  title="Average % gained or lost per trade, after slippage and fees. Does not grow with the account, so every year counts the same.">
                Avg % per trade</th>
              <th className="px-4 py-2 text-right font-normal"
                  title="Sum of winning % ÷ sum of losing %. Above 1.00 = this day makes money.">
                Profit factor</th>
              <th className="px-4 py-2 text-right font-normal"
                  title="Dollar P&L. Grows with the account, so it over-weights recent years — rank on Avg % instead.">
                Total P&amp;L</th>
              <th className="px-4 py-2 text-right font-normal"
                  title="Calendar years where this day was net positive, out of the years it traded.">
                Years green</th>
              <th className="px-4 py-2 text-right font-normal"
                  title="How far the average trade is from zero, measured in 'noise widths'. Within ±2, luck can easily explain it.">
                t-stat</th>
              <th className="px-4 py-2 text-right font-normal">Verdict</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const pos = (r.mean ?? 0) >= 0;
              const w = r.n ? (Math.abs(r.mean) / maxAbs) * 50 : 0;
              return (
                <tr key={r.name} className="border-b border-line/50 hover:bg-bg-elev/30">
                  <td className="px-4 py-1.5 text-text">{r.name}</td>
                  <td className="px-4 py-1.5 text-right">{fmtInt(r.n)}</td>
                  <td className="px-4 py-1.5 text-right">{r.n ? fmtPct(r.winRate, false) : "—"}</td>
                  <td className="px-4 py-1.5">
                    <div className="flex items-center gap-2">
                      <div className="flex-1 h-4 bg-bg-elev/40 rounded relative min-w-[80px]">
                        <div className="absolute top-0 bottom-0 left-1/2 w-px bg-line" />
                        {r.n > 0 && (
                          <div className={`absolute top-0 bottom-0 left-1/2 ${pos ? "bg-profit/40" : "bg-loss/40"}`}
                               style={{ width: `${w}%`, transform: pos ? "" : "translateX(-100%)" }} />
                        )}
                      </div>
                      <span className={`w-16 text-right ${r.n ? (pos ? "text-profit" : "text-loss") : "text-muted"}`}>
                        {r.n ? fmtPct(r.mean) : "—"}
                      </span>
                    </div>
                  </td>
                  <td className={`px-4 py-1.5 text-right ${r.pf == null ? "text-muted" : r.pf >= 1 ? "text-profit" : "text-loss"}`}>
                    {r.pf == null ? "—" : fmtNum(r.pf)}
                  </td>
                  <td className={`px-4 py-1.5 text-right ${r.n ? (r.usd >= 0 ? "text-profit" : "text-loss") : "text-muted"}`}>
                    {r.n ? fmtUsd(r.usd) : "—"}
                  </td>
                  <td className="px-4 py-1.5 text-right">{r.n ? `${r.greenYears} / ${r.totalYears}` : "—"}</td>
                  <td className="px-4 py-1.5 text-right">{r.tStat == null ? "—" : fmtNum(r.tStat)}</td>
                  <td className={`px-4 py-1.5 text-right ${r.verdict.cls}`}>{r.verdict.label}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-line bg-bg-panel/40 p-4 text-xs text-muted space-y-1">
        <div className="text-[10px] uppercase tracking-wider mb-1">How to read this</div>
        <div>· With 7 days, one is always "best" — luck alone picks a winner. Rank on <span className="text-text">Avg % per trade</span>, not dollars.</div>
        <div>· Trust a day only if it has 30+ trades, a t-stat beyond ±2, <span className="text-text">and</span> is green in most years. Even then, about 1 in 4 runs shows a "Likely" day by chance.</div>
        <div>· If you switch days off because of this page, re-test on data you didn't pick them from — another coin, walk-forward, or the holdout. Re-running the same backtest with the bad days removed will always look better, and proves nothing.</div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// HOURS — per-hour performance + a "does it hold up later?" overfit check
// ---------------------------------------------------------------------------

function _stats(rets) {
  const n = rets.length;
  if (!n) return { n, mean: null, sd: null, tStat: null };
  const mean = rets.reduce((a, b) => a + b, 0) / n;
  const sd = n >= 2 ? Math.sqrt(rets.reduce((a, r) => a + (r - mean) ** 2, 0) / (n - 1)) : null;
  return { n, mean, sd, tStat: sd > 0 ? mean / (sd / Math.sqrt(n)) : null };
}

function _ranks(xs) {
  const order = xs.map((v, i) => [v, i]).sort((a, b) => a[0] - b[0]);
  const r = Array(xs.length);
  order.forEach(([, i], k) => { r[i] = k; });
  return r;
}

function _corr(a, b) {
  const n = a.length;
  if (n < 3) return null;
  const ma = a.reduce((s, x) => s + x, 0) / n, mb = b.reduce((s, x) => s + x, 0) / n;
  let num = 0, da = 0, db = 0;
  for (let i = 0; i < n; i++) { num += (a[i] - ma) * (b[i] - mb); da += (a[i] - ma) ** 2; db += (b[i] - mb) ** 2; }
  return da > 0 && db > 0 ? num / Math.sqrt(da * db) : null;
}

const _hh = (h) => `${String(h).padStart(2, "0")}:00`;

function HoursTab({ trades }) {
  const [size, setSize] = useState(1);   // hours per bucket
  const nb = 24 / size;

  const data = useMemo(() => {
    const ts = (trades || []).filter((t) => t.entry_time != null);
    if (!ts.length) return null;
    // Split in time: the first half of the trades vs the second half.
    const sortedT = ts.map((t) => t.entry_time).sort((a, b) => a - b);
    const mid = sortedT[Math.floor(sortedT.length / 2)];
    const b = Array.from({ length: nb }, (_, i) => ({ i, all: [], first: [], second: [], usd: 0, years: {} }));
    for (const t of ts) {
      const dt = new Date(t.entry_time * 1000);
      const k = b[Math.floor(dt.getUTCHours() / size)];
      const r = _netPct(t);
      k.all.push(r);
      (t.entry_time < mid ? k.first : k.second).push(r);
      k.usd += t.pnl_dollars ?? 0;
      const yr = dt.getUTCFullYear();
      k.years[yr] = (k.years[yr] ?? 0) + r;
    }
    const rows = b.map((k) => {
      const s = _stats(k.all);
      const gp = k.all.filter((r) => r > 0).reduce((a, x) => a + x, 0);
      const gl = -k.all.filter((r) => r < 0).reduce((a, x) => a + x, 0);
      const yv = Object.values(k.years);
      return {
        label: size === 1 ? _hh(k.i) : `${_hh(k.i * size)}–${_hh((k.i + 1) * size)}`,
        ...s,
        winRate: s.n ? (k.all.filter((r) => r > 0).length / s.n) * 100 : null,
        pf: gl > 0 ? gp / gl : null,
        usd: k.usd,
        m1: _stats(k.first).mean, n1: k.first.length,
        m2: _stats(k.second).mean, n2: k.second.length,
        second: k.second,
        greenYears: yv.filter((v) => v > 0).length, totalYears: yv.length,
        verdict: _dayVerdict(s.n, s.tStat),
      };
    });

    // Overfit check: choose the best quarter of buckets using ONLY the first half,
    // then see how those same buckets did in the second half vs the rest.
    const eligible = rows.filter((r) => r.n1 >= 10 && r.n2 >= 10);
    const topN = Math.max(1, Math.round(nb / 4));
    let check = null;
    if (eligible.length >= topN + 2) {
      const picked = [...eligible].sort((x, y) => y.m1 - x.m1).slice(0, topN);
      const pickedSet = new Set(picked.map((r) => r.label));
      const later = picked.flatMap((r) => r.second);
      const rest = rows.filter((r) => !pickedSet.has(r.label)).flatMap((r) => r.second);
      const a = _stats(later), c = _stats(rest);
      const se = Math.sqrt((a.sd ** 2) / Math.max(1, a.n) + (c.sd ** 2) / Math.max(1, c.n));
      const tDiff = se > 0 ? (a.mean - c.mean) / se : null;
      const rho = _corr(_ranks(eligible.map((r) => r.m1)), _ranks(eligible.map((r) => r.m2)));
      let verdict;
      if (a.n < 30 || c.n < 30 || tDiff == null) verdict = { label: "Too few trades to judge", cls: "text-muted", tone: "neutral" };
      else if (a.mean > c.mean && tDiff >= 2) verdict = { label: "Holds up — looks real", cls: "text-profit", tone: "profit" };
      else if (a.mean > c.mean) verdict = { label: "Weak — could still be luck", cls: "text-text", tone: "neutral" };
      else verdict = { label: "Fades — the best hours were luck", cls: "text-loss", tone: "loss" };
      check = { picked, laterMean: a.mean, laterN: a.n, restMean: c.mean, restN: c.n, tDiff, rho, verdict,
                split: mid, nElig: eligible.length };
    }
    return { rows, check };
  }, [trades, size, nb]);

  if (!data) {
    return <div className="rounded-xl border border-line bg-bg-panel/60 p-10 text-center text-muted">no trades</div>;
  }
  const { rows, check } = data;
  const traded = rows.filter((r) => r.n > 0);
  const best = traded.reduce((x, r) => (r.mean > x.mean ? r : x));
  const worst = traded.reduce((x, r) => (r.mean < x.mean ? r : x));
  const solid = rows.filter((r) => r.n >= 30 && r.tStat != null && Math.abs(r.tStat) >= 2);
  const luck = (nb * 0.05).toFixed(1).replace(/\.0$/, "");
  const maxAbs = Math.max(1e-9, ...traded.map((r) => Math.abs(r.mean)));
  const pctCls = (v) => (v == null ? "text-muted" : v >= 0 ? "text-profit" : "text-loss");

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 text-[11px] text-muted">
        <span>Group by</span>
        {[1, 2, 4].map((s) => (
          <button key={s} onClick={() => setSize(s)}
                  className={`px-2 py-0.5 rounded border ${size === s ? "border-accent-blue text-text" : "border-line"}`}>
            {s} {s === 1 ? "hour" : "hours"}
          </button>
        ))}
        <span className="ml-2">· UTC hour the trade opened</span>
      </div>

      <InsightCard rows={[
        [`Best ${size === 1 ? "hour" : "block"}`, best.label, `${fmtPct(best.mean)} per trade · ${fmtInt(best.n)} trades`,
         best.mean >= 0 ? "profit" : "loss"],
        [`Worst ${size === 1 ? "hour" : "block"}`, worst.label, `${fmtPct(worst.mean)} per trade · ${fmtInt(worst.n)} trades`,
         worst.mean >= 0 ? "profit" : "loss"],
        [`Look real on their own`, `${solid.length} of ${traded.length}`,
         `luck alone gives about ${luck}`, "neutral"],
        [`Holds up later?`, check ? check.verdict.label : "Too few trades to judge",
         check ? `best ${check.picked.length} from the 1st half: ${fmtPct(check.laterMean)} later vs ${fmtPct(check.restMean)} for the rest`
               : "needs 10+ trades per group in each half",
         check ? check.verdict.tone : "neutral"],
      ]} />

      {check && (
        <div className="rounded-xl border border-line bg-bg-panel/60 p-4 text-xs space-y-1">
          <div className="text-[10px] uppercase tracking-wider text-muted mb-1">Overfit check — pick on the past, grade on the future</div>
          <div className="text-muted">
            Trades are split in time at <span className="text-text">{fmtDateLong(check.split)}</span>.
            Using only the <span className="text-text">first half</span>, the best {check.picked.length} were:{" "}
            <span className="text-text">{check.picked.map((r) => r.label).join(", ")}</span>.
          </div>
          <div className="text-muted">
            In the <span className="text-text">second half</span> those made{" "}
            <span className={pctCls(check.laterMean)}>{fmtPct(check.laterMean)}</span> per trade
            ({fmtInt(check.laterN)} trades) vs{" "}
            <span className={pctCls(check.restMean)}>{fmtPct(check.restMean)}</span> for all other times
            ({fmtInt(check.restN)} trades). Gap in noise widths (t):{" "}
            <span className="text-text">{check.tDiff == null ? "—" : fmtNum(check.tDiff)}</span>.
          </div>
          <div className="text-muted">
            Same order in both halves? Rank agreement{" "}
            <span className="text-text">{check.rho == null ? "—" : fmtNum(check.rho)}</span>{" "}
            (1.00 = identical order, 0.00 = no link, below 0 = reversed) across {fmtInt(check.nElig)} groups.
          </div>
          <div className={`pt-1 ${check.verdict.cls}`}>Verdict: {check.verdict.label}</div>
        </div>
      )}

      <div className="rounded-xl border border-line bg-bg-panel/60 overflow-x-auto">
        <div className="px-4 py-2 text-[10px] uppercase tracking-wider text-muted border-b border-line">
          Performance by {size === 1 ? "hour" : `${size}-hour block`} (UTC)
        </div>
        <table className="w-full text-xs font-mono">
          <thead>
            <tr className="text-muted text-[10px] border-b border-line">
              <th className="px-4 py-2 text-left font-normal">Opened</th>
              <th className="px-4 py-2 text-right font-normal">Trades</th>
              <th className="px-4 py-2 text-right font-normal">Win rate</th>
              <th className="px-4 py-2 text-left font-normal w-1/5"
                  title="Average % gained or lost per trade, after slippage and fees.">Avg % per trade</th>
              <th className="px-4 py-2 text-right font-normal"
                  title="Average % per trade in the first half of the period">1st half</th>
              <th className="px-4 py-2 text-right font-normal"
                  title="Average % per trade in the second half of the period">2nd half</th>
              <th className="px-4 py-2 text-right font-normal"
                  title="Sum of winning % ÷ sum of losing %. Above 1.00 = makes money.">Profit factor</th>
              <th className="px-4 py-2 text-right font-normal"
                  title="Calendar years where this time was net positive, out of the years it traded.">Years green</th>
              <th className="px-4 py-2 text-right font-normal"
                  title="How far the average trade is from zero, in 'noise widths'. Within ±2, luck can explain it.">t-stat</th>
              <th className="px-4 py-2 text-right font-normal">Verdict</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const pos = (r.mean ?? 0) >= 0;
              const w = r.n ? (Math.abs(r.mean) / maxAbs) * 50 : 0;
              const flipped = r.m1 != null && r.m2 != null && r.n1 >= 10 && r.n2 >= 10 && (r.m1 >= 0) !== (r.m2 >= 0);
              return (
                <tr key={r.label} className="border-b border-line/50 hover:bg-bg-elev/30">
                  <td className="px-4 py-1.5 text-text">{r.label}</td>
                  <td className="px-4 py-1.5 text-right">{fmtInt(r.n)}</td>
                  <td className="px-4 py-1.5 text-right">{r.n ? fmtPct(r.winRate, false) : "—"}</td>
                  <td className="px-4 py-1.5">
                    <div className="flex items-center gap-2">
                      <div className="flex-1 h-4 bg-bg-elev/40 rounded relative min-w-[80px]">
                        <div className="absolute top-0 bottom-0 left-1/2 w-px bg-line" />
                        {r.n > 0 && (
                          <div className={`absolute top-0 bottom-0 left-1/2 ${pos ? "bg-profit/40" : "bg-loss/40"}`}
                               style={{ width: `${w}%`, transform: pos ? "" : "translateX(-100%)" }} />
                        )}
                      </div>
                      <span className={`w-16 text-right ${r.n ? pctCls(r.mean) : "text-muted"}`}>
                        {r.n ? fmtPct(r.mean) : "—"}
                      </span>
                    </div>
                  </td>
                  <td className={`px-4 py-1.5 text-right ${pctCls(r.m1)}`}>{r.m1 == null ? "—" : fmtPct(r.m1)}</td>
                  <td className={`px-4 py-1.5 text-right ${pctCls(r.m2)}`}
                      title={flipped ? "Flipped sign between halves — a sign of luck" : ""}>
                    {r.m2 == null ? "—" : fmtPct(r.m2)}{flipped ? " ↺" : ""}
                  </td>
                  <td className={`px-4 py-1.5 text-right ${r.pf == null ? "text-muted" : r.pf >= 1 ? "text-profit" : "text-loss"}`}>
                    {r.pf == null ? "—" : fmtNum(r.pf)}
                  </td>
                  <td className="px-4 py-1.5 text-right">{r.n ? `${r.greenYears} / ${r.totalYears}` : "—"}</td>
                  <td className="px-4 py-1.5 text-right">{r.tStat == null ? "—" : fmtNum(r.tStat)}</td>
                  <td className={`px-4 py-1.5 text-right ${r.verdict.cls}`}>{r.verdict.label}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-line bg-bg-panel/40 p-4 text-xs text-muted space-y-1">
        <div className="text-[10px] uppercase tracking-wider mb-1">How to read this</div>
        <div>· With {nb} groups, one is always "best" and about {luck} will look "Likely" by pure luck. A good-looking hour on its own proves nothing.</div>
        <div>· The <span className="text-text">overfit check</span> is the honest test: it picks the best times using only the first half of the history, then grades them on the second half they never saw. "Fades" means a time filter built from this page would have been curve-fitting.</div>
        <div>· ↺ marks a time that made money in one half and lost in the other — a classic sign of luck.</div>
        <div>· Even if it "holds up", confirm a time filter on another coin, a walk-forward, or the holdout before you trade it.</div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// MONTHLY
// ---------------------------------------------------------------------------

function MonthlyTab({ result }) {
  const rows = result.analytics.monthly_returns || [];
  const max = Math.max(1, ...rows.map((r) => Math.abs(r.pnl_dollars)));
  const startingCapital = result.stats?.starting_capital ?? result.risk_config?.starting_capital ?? 0;

  // Annual P&L — group monthly_returns by year.
  const annualRows = useMemo(() => {
    if (!rows.length) return [];
    const byYear = {};
    rows.forEach((m) => {
      const yr = (m.month ?? "").slice(0, 4);
      if (!yr) return;
      if (!byYear[yr]) byYear[yr] = { year: yr, pnl: 0, trades: 0, greenMonths: 0, total: 0 };
      byYear[yr].pnl += m.pnl_dollars;
      byYear[yr].trades += m.trades;
      byYear[yr].greenMonths += m.pnl_dollars >= 0 ? 1 : 0;
      byYear[yr].total += 1;
    });
    return Object.values(byYear).sort((a, b) => a.year.localeCompare(b.year));
  }, [rows]);

  const insights = useMemo(() => {
    if (!rows.length) return null;
    const best   = rows.reduce((b, r) => (r.pnl_dollars > b.pnl_dollars ? r : b), rows[0]);
    const worst  = rows.reduce((b, r) => (r.pnl_dollars < b.pnl_dollars ? r : b), rows[0]);
    const busiest = rows.reduce((b, r) => (r.trades > b.trades ? r : b), rows[0]);
    const calmest = rows.reduce((b, r) => (r.trades < b.trades ? r : b), rows[0]);
    const wins = rows.filter((r) => r.pnl_dollars > 0);
    const losses = rows.filter((r) => r.pnl_dollars < 0);
    const totalPnl = rows.reduce((s, r) => s + r.pnl_dollars, 0);
    const avgPnl = totalPnl / rows.length;
    const totalTrades = rows.reduce((s, r) => s + r.trades, 0);
    const avgPerMonth = totalTrades / rows.length;

    // Trades vs PnL: "more trades = better PnL?" → simple correlation sign.
    const xs = rows.map((r) => r.trades);
    const ys = rows.map((r) => r.pnl_dollars);
    const xm = xs.reduce((a, b) => a + b, 0) / xs.length;
    const ym = ys.reduce((a, b) => a + b, 0) / ys.length;
    let num = 0, dx2 = 0, dy2 = 0;
    for (let i = 0; i < xs.length; i++) {
      const dx = xs[i] - xm, dy = ys[i] - ym;
      num += dx * dy; dx2 += dx * dx; dy2 += dy * dy;
    }
    const denom = Math.sqrt(dx2 * dy2);
    const corr = denom > 0 ? num / denom : 0;
    const corrLabel = Math.abs(corr) < 0.15
      ? "no clear relationship between trade count & PnL"
      : corr > 0
        ? `more trades tends to MORE PnL (corr ${fmtNum(corr)})`
        : `more trades tends to LESS PnL (corr ${fmtNum(corr)})`;

    return { best, worst, busiest, calmest, wins, losses, totalPnl, avgPnl, avgPerMonth, corrLabel, monthCount: rows.length };
  }, [rows]);

  return (
    <div className="space-y-3">
      {insights && (
        <InsightCard rows={[
          [`Best month`,    insights.best.month,    fmtUsd(insights.best.pnl_dollars),  "profit"],
          [`Worst month`,   insights.worst.month,   fmtUsd(insights.worst.pnl_dollars), "loss"],
          [`Busiest month`, insights.busiest.month, `${fmtInt(insights.busiest.trades)} trades · ${fmtUsd(insights.busiest.pnl_dollars)}`, "neutral"],
          [`Calmest month`, insights.calmest.month, `${fmtInt(insights.calmest.trades)} trades · ${fmtUsd(insights.calmest.pnl_dollars)}`, "neutral"],
          [`Win/loss months`, `${insights.wins.length} W / ${insights.losses.length} L`, `${fmtNum(insights.wins.length / insights.monthCount * 100)}% green`, insights.wins.length >= insights.losses.length ? "profit" : "loss"],
          [`Avg per month`,   `${fmtUsd(insights.avgPnl)}`, `${fmtNum(insights.avgPerMonth)} trades`, insights.avgPnl >= 0 ? "profit" : "loss"],
          [`Trades ↔ PnL`,    insights.corrLabel, "", "neutral"],
        ]} />
      )}

      <div className="rounded-xl border border-line bg-bg-panel/60 p-4 space-y-3">
        <div className="text-[10px] uppercase tracking-wider text-muted">Monthly P&amp;L</div>
        {rows.length === 0 && <div className="text-sm text-muted py-4">no trades</div>}
        <div className="space-y-1">
          {rows.map((r) => {
            const pos = r.pnl_dollars >= 0;
            const pct = (Math.abs(r.pnl_dollars) / max) * 100;
            return (
              <div key={r.month} className="flex items-center gap-3 text-xs font-mono">
                <span className="w-20 text-muted">{r.month}</span>
                <div className="flex-1 h-5 bg-bg-elev/40 rounded relative">
                  <div
                    className={`absolute top-0 bottom-0 left-1/2 ${pos ? "bg-profit/40" : "bg-loss/40"}`}
                    style={{ width: `${pct / 2}%`, transform: pos ? "" : "translateX(-100%)" }}
                  />
                </div>
                <span className={`w-28 text-right ${pos ? "text-profit" : "text-loss"}`}>{fmtUsd(r.pnl_dollars)}</span>
                <span className="w-14 text-right text-muted">{fmtInt(r.trades)} t</span>
              </div>
            );
          })}
        </div>
      </div>

      {annualRows.length > 0 && (
        <div className="rounded-xl border border-line bg-bg-panel/60 overflow-hidden">
          <div className="px-4 py-2 text-[10px] uppercase tracking-wider text-muted border-b border-line">Annual P&amp;L</div>
          <table className="w-full text-xs font-mono">
            <thead>
              <tr className="text-muted text-[10px] border-b border-line">
                <th className="px-4 py-2 text-left font-normal">Year</th>
                <th className="px-4 py-2 text-right font-normal">Net P&amp;L</th>
                <th className="px-4 py-2 text-right font-normal"
                    title="Each year's P&L ÷ original starting capital. For compounding (crypto %-of-equity) runs, return on that year's opening equity would be lower in later profitable years.">
                  Return % (of starting capital)</th>
                <th className="px-4 py-2 text-right font-normal">Trades</th>
                <th className="px-4 py-2 text-right font-normal">Green Months</th>
              </tr>
            </thead>
            <tbody>
              {annualRows.map((yr) => {
                const pos = yr.pnl >= 0;
                const retPct = startingCapital > 0 ? yr.pnl / startingCapital * 100 : null;
                return (
                  <tr key={yr.year} className="border-b border-line/50 hover:bg-bg-elev/30">
                    <td className="px-4 py-1.5 text-muted">{yr.year}</td>
                    <td className={`px-4 py-1.5 text-right ${pos ? "text-profit" : "text-loss"}`}>{fmtUsd(yr.pnl)}</td>
                    <td className={`px-4 py-1.5 text-right ${pos ? "text-profit" : "text-loss"}`}>{retPct != null ? fmtPct(retPct) : "—"}</td>
                    <td className="px-4 py-1.5 text-right">{fmtInt(yr.trades)}</td>
                    <td className="px-4 py-1.5 text-right">{yr.greenMonths} / {yr.total}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// DRAWDOWN
// ---------------------------------------------------------------------------

function DrawdownTab({ result }) {
  // `drawdown_curve` is exactly equity.map(time, drawdown), so the backend no
  // longer ships it (it was 12 MB per slice on a long backtest). Derive it here
  // when absent; older cached results that still carry it are used as-is.
  const dd = useMemo(
    () => result.analytics?.drawdown_curve
      || (result.equity || []).map((p) => ({ time: p.time, drawdown: p.drawdown })),
    [result],
  );
  const ddShape = result.analytics?.advanced?.drawdown || {};
  const startingCapital = result.stats?.starting_capital ?? result.risk_config?.starting_capital ?? 100000;

  // Outer panel has padding; the SVG lives in an inner ref-tracked box
  // that excludes padding so width math never overflows.
  const innerRef = useRef(null);
  const [size, setSize] = useState({ w: 800, h: 320 });
  const [hover, setHover] = useState(null);

  useEffect(() => {
    const el = innerRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      const r = el.getBoundingClientRect();
      setSize({ w: Math.max(200, Math.floor(r.width)), h: 320 });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const pad = { l: 64, r: 16, t: 12, b: 26 };
  const innerW = Math.max(1, size.w - pad.l - pad.r);
  const innerH = Math.max(1, size.h - pad.t - pad.b);

  const sampled = useMemo(() => {
    if (dd.length === 0) return [];
    const max = Math.min(dd.length, Math.max(800, innerW * 2));
    if (dd.length <= max) return dd;
    const step = Math.max(1, Math.floor(dd.length / max));
    const out = [];
    for (let i = 0; i < dd.length; i += step) out.push(dd[i]);
    if (out[out.length - 1] !== dd[dd.length - 1]) out.push(dd[dd.length - 1]);
    return out;
  }, [dd, innerW]);

  if (dd.length === 0) {
    return (
      <div className="rounded-xl border border-line bg-bg-panel/60 p-6 text-sm text-muted text-center">
        no drawdown data — run a backtest with trades
      </div>
    );
  }

  const tMin = sampled[0].time, tMax = sampled[sampled.length - 1].time;
  const dMin = Math.min(0, ...sampled.map((p) => p.drawdown));
  const dMax = 0;
  const xOf = (t) => pad.l + ((t - tMin) / (tMax - tMin || 1)) * innerW;
  const yOf = (v) => pad.t + (1 - (v - dMin) / (dMax - dMin || 1)) * innerH;

  let path = "";
  for (let i = 0; i < sampled.length; i++) {
    path += (i === 0 ? "M" : "L") + xOf(sampled[i].time).toFixed(1) + "," + yOf(sampled[i].drawdown).toFixed(1);
  }
  const area = `${path} L${xOf(tMax).toFixed(1)},${yOf(0).toFixed(1)} L${xOf(tMin).toFixed(1)},${yOf(0).toFixed(1)} Z`;

  // X-axis date ticks (5).
  const xTicks = Array.from({ length: 5 }, (_, i) => {
    const t = tMin + ((tMax - tMin) * i) / 4;
    const isFirst = i === 0;
    const isLast = i === 4;
    return { t, x: xOf(t), anchor: isFirst ? "start" : isLast ? "end" : "middle" };
  });

  const onMouseMove = (e) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const x = e.clientX - rect.left;
    if (x < pad.l || x > size.w - pad.r) { setHover(null); return; }
    const t = tMin + ((x - pad.l) / innerW) * (tMax - tMin);
    // Nearest by time (binary search).
    let lo = 0, hi = sampled.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (sampled[mid].time < t) lo = mid + 1;
      else hi = mid;
    }
    setHover({ x, point: sampled[lo] });
  };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <KpiCard title="Max DD (peak-rel)" value={`${fmtNum(ddShape.max_drawdown_pct)}%`}
                 sub="deepest point, % of peak" positive={false} />
        <KpiCard title="DD duration"
                 value={fmtBarsDuration(ddShape.max_drawdown_duration_bars, result.timeframe)}
                 sub="longest underwater stretch" />
        <KpiCard title="Time to recover"
                 value={ddShape.time_to_recovery_bars != null
                   ? fmtBarsDuration(ddShape.time_to_recovery_bars, result.timeframe)
                   : "—"}
                 sub={ddShape.recovered_from_deepest_dd === false
                   ? "did not regain pre-DD peak"
                   : "from deepest trough"}
                 positive={ddShape.recovered_from_deepest_dd !== false} />
        <KpiCard title="DD at backtest end"
                 value={(ddShape.open_drawdown_pct ?? 0) >= -0.01
                   ? "at ATH"
                   : `${fmtNum(ddShape.open_drawdown_pct)}%`}
                 sub={ddShape.final_equity_above_start
                   ? "(profitable run, % below ATH)"
                   : "below starting capital"}
                 positive={(ddShape.open_drawdown_pct ?? 0) > -3
                   && ddShape.final_equity_above_start !== false} />
      </div>

      <div className="rounded-xl border border-line bg-bg-panel/60 p-4 w-full overflow-hidden">
        <div className="text-[10px] uppercase tracking-wider text-muted mb-2">
          Drawdown (% of starting capital) · max {fmtNum(dMin)}% ({fmtUsd(dMin / 100 * startingCapital)}) · {sampled.length} pts
          — KPI above is peak-relative, so the two can differ
        </div>
        <div ref={innerRef} className="relative w-full">
        <svg width={size.w} height={size.h} className="block"
             onMouseMove={onMouseMove} onMouseLeave={() => setHover(null)}>
          <line x1={pad.l} x2={size.w - pad.r} y1={yOf(0)} y2={yOf(0)}
                stroke="rgba(229,231,235,0.3)" strokeWidth="0.6" />
          <path d={area} fill="rgba(239,68,68,0.18)" />
          <path d={path} fill="none" stroke="#ef4444" strokeWidth="1.5" />

          {/* Y axis labels */}
          <text x={pad.l - 6} y={yOf(0) + 3} textAnchor="end"
                className="fill-muted" fontSize="10" fontFamily="JetBrains Mono, monospace">0%</text>
          <text x={pad.l - 6} y={yOf(dMin) + 3} textAnchor="end"
                className="fill-muted" fontSize="10" fontFamily="JetBrains Mono, monospace">{fmtNum(dMin)}%</text>

          {/* X axis */}
          {xTicks.map((tk, i) => (
            <g key={i}>
              <line x1={tk.x} x2={tk.x} y1={size.h - pad.b} y2={size.h - pad.b + 4}
                    stroke="rgba(107,114,128,0.6)" strokeWidth="0.6" />
              <text x={tk.x} y={size.h - 8} textAnchor={tk.anchor}
                    className="fill-muted" fontSize="10" fontFamily="JetBrains Mono, monospace">
                {new Date(tk.t * 1000).toISOString().slice(0, 10)}
              </text>
            </g>
          ))}

          {/* Hover crosshair */}
          {hover && (
            <g pointerEvents="none">
              <line x1={hover.x} x2={hover.x} y1={pad.t} y2={size.h - pad.b}
                    stroke="rgba(229,231,235,0.3)" strokeDasharray="2 3" />
              <circle cx={xOf(hover.point.time)} cy={yOf(hover.point.drawdown)} r={3.5} fill="#ef4444" />
            </g>
          )}
        </svg>

        {/* Hover tooltip */}
        {hover && (
          <div
            className="absolute z-20 px-2 py-1 rounded-md border border-line bg-bg-panel/95 text-[11px] font-mono pointer-events-none whitespace-nowrap"
            style={{ left: Math.min(hover.x + 10, size.w - 200), top: pad.t + 4 }}
          >
            <div className="text-muted">{new Date(hover.point.time * 1000).toISOString().replace("T", " ").slice(0, 16)}Z</div>
            <div className="text-loss">{fmtNum(hover.point.drawdown)}%</div>
            <div className="text-loss/80">{fmtUsd(hover.point.drawdown / 100 * startingCapital)}</div>
          </div>
        )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// DISTRIBUTION PANEL — shared histogram bar-row component
// ---------------------------------------------------------------------------

function DistributionPanel({ title, bins, formatBin, positiveCenter }) {
  const max = Math.max(1, ...bins.map((b) => b.count));
  return (
    <div className="rounded-xl border border-line bg-bg-panel/60 p-4">
      <div className="text-[10px] uppercase tracking-wider text-muted mb-2">{title}</div>
      <div className="space-y-1">
        {bins.length === 0 && <div className="text-sm text-muted py-4">no trades</div>}
        {bins.map((b, i) => {
          const w = (b.count / max) * 100;
          const center = positiveCenter == null
            ? false
            : (b.bin_lo + b.bin_hi) / 2 >= positiveCenter;
          const cls = positiveCenter == null
            ? "bg-accent-blue/40"
            : center ? "bg-profit/40" : "bg-loss/40";
          return (
            <div key={i} className="flex items-center gap-2 text-[11px] font-mono">
              <span className="w-44 text-muted">{formatBin(b)}</span>
              <div className="flex-1 h-4 bg-bg-elev/40 rounded">
                <div className={`h-4 rounded ${cls}`} style={{ width: `${w}%` }} />
              </div>
              <span className="w-10 text-right text-muted">{fmtInt(b.count)}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// GAUSSIAN FIT — empirical distribution vs Normal, fat-tail detection
// ---------------------------------------------------------------------------

function GaussianTab({ result }) {
  const adv = result?.analytics?.advanced?.distribution;
  const bins = result?.analytics?.distribution_pnl_pct || [];

  const moments = useMemo(() => {
    const trades = result?.trades || [];
    if (trades.length < 2) return null;
    const xs = trades.map((t) => Number(t.pnl_pct_equity) || 0);
    const n = xs.length;
    const mean = xs.reduce((s, v) => s + v, 0) / n;
    const variance = xs.reduce((s, v) => s + (v - mean) ** 2, 0) / (n - 1);
    const std = Math.sqrt(variance);
    return { n, mean, std };
  }, [result]);

  if (!adv || !moments || bins.length === 0) {
    return (
      <div className="rounded-xl border border-line bg-bg-panel/60 p-6 text-sm text-muted text-center">
        Not enough trade data for distribution fit (need ≥ 2 trades).
      </div>
    );
  }

  const skew = adv.skewness;
  const kurt = adv.kurtosis_excess;
  const tail = adv.tail_ratio;
  const { mean, std, n } = moments;

  const isFatTailed  = kurt != null && kurt > 1;
  const isThinTailed = kurt != null && kurt < -1;
  const isSkewed     = skew != null && Math.abs(skew) > 1;
  const verdict = isFatTailed
    ? `Fat-tailed — extreme outcomes ${skew != null && skew < 0 ? "skew toward losses" : "more likely than Normal"}`
    : isThinTailed
      ? "Thin-tailed — more concentrated than Normal"
      : isSkewed
        ? `Skewed ${skew > 0 ? "right (winners outweigh losers)" : "left (tail risk on the loss side)"}`
        : "Approximately Gaussian";
  const verdictTone = (isFatTailed && skew != null && skew < 0) || (isSkewed && skew < 0)
    ? "text-loss"
    : (isFatTailed && skew >= 0) || (isSkewed && skew > 0)
      ? "text-profit"
      : "text-text";

  // SVG geometry
  const W = 800, H = 280;
  const pad = { l: 40, r: 16, t: 12, b: 28 };
  const innerW = W - pad.l - pad.r;
  const innerH = H - pad.t - pad.b;

  const binMin = bins[0].bin_lo;
  const binMax = bins[bins.length - 1].bin_hi;
  const binWidth = bins[0].bin_hi - bins[0].bin_lo;
  const maxCount = Math.max(1, ...bins.map((b) => b.count));

  // Scale a Normal PDF to histogram counts: expected count in a bin of
  // width `binWidth` is n * binWidth * pdf(x).
  const gaussCount = (x) => {
    if (std <= 0) return 0;
    const z = (x - mean) / std;
    return n * binWidth * (1 / (std * Math.sqrt(2 * Math.PI))) * Math.exp(-0.5 * z * z);
  };

  const xOf = (v) => pad.l + ((v - binMin) / (binMax - binMin || 1)) * innerW;
  const yOf = (c) => pad.t + (1 - c / maxCount) * innerH;

  const samples = 120;
  let gaussPath = "";
  for (let i = 0; i <= samples; i++) {
    const x = binMin + ((binMax - binMin) * i) / samples;
    const c = Math.min(gaussCount(x), maxCount * 1.15);
    gaussPath += (i === 0 ? "M" : "L") + xOf(x).toFixed(1) + "," + yOf(c).toFixed(1);
  }

  const xTicks = [0, 0.25, 0.5, 0.75, 1].map((p) => {
    const v = binMin + (binMax - binMin) * p;
    return { v, x: xOf(v) };
  });

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-line bg-bg-panel/60 p-6">
        <div className="text-[10px] uppercase tracking-wider text-muted mb-1">
          Distribution Fit · per-trade equity returns vs Normal
        </div>
        <div className={`text-2xl font-mono ${verdictTone}`}>{verdict}</div>
        <div className="text-xs text-muted mt-1 font-mono">
          μ = {fmtNum(mean)}% · σ = {fmtNum(std)}% · n = {fmtInt(n)} trades
        </div>
      </div>

      <div className="rounded-xl border border-line bg-bg-panel/60 p-4 overflow-x-auto">
        <div className="text-[10px] uppercase tracking-wider text-muted mb-2 flex gap-4">
          <span className="flex items-center gap-1">
            <span className="inline-block w-3 h-3 bg-profit/40" /> empirical (winners)
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block w-3 h-3 bg-loss/40" /> empirical (losers)
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block w-3 h-0.5 bg-accent-blue" /> Normal(μ, σ)
          </span>
        </div>
        <svg width={W} height={H} className="block w-full" viewBox={`0 0 ${W} ${H}`}>
          {bins.map((b, i) => {
            const x = xOf(b.bin_lo);
            const w = Math.max(1, xOf(b.bin_hi) - x - 1);
            const y = yOf(b.count);
            const h = (H - pad.b) - y;
            const center = (b.bin_lo + b.bin_hi) / 2;
            const cls = center >= 0 ? "fill-profit/40" : "fill-loss/40";
            return <rect key={i} x={x} y={y} width={w} height={Math.max(0, h)} className={cls} />;
          })}
          <path d={gaussPath} fill="none" stroke="#3b82f6" strokeWidth="2" />
          {binMin <= 0 && binMax >= 0 && (
            <line x1={xOf(0)} x2={xOf(0)} y1={pad.t} y2={H - pad.b}
                  stroke="rgba(229,231,235,0.4)" strokeDasharray="2 3" />
          )}
          <line x1={pad.l} x2={W - pad.r} y1={H - pad.b} y2={H - pad.b}
                stroke="rgba(107,114,128,0.4)" />
          {xTicks.map((t, i) => (
            <g key={i}>
              <line x1={t.x} x2={t.x} y1={H - pad.b} y2={H - pad.b + 4}
                    stroke="rgba(107,114,128,0.6)" />
              <text x={t.x} y={H - 10} textAnchor="middle"
                    className="fill-muted" fontSize="10" fontFamily="JetBrains Mono, monospace">
                {fmtNum(t.v)}%
              </text>
            </g>
          ))}
        </svg>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <KpiCard title="Skewness" value={skew != null ? fmtNum(skew) : "—"}
                 sub={skew == null ? "—"
                   : Math.abs(skew) < 0.5 ? "symmetric"
                   : skew > 0 ? "right-skewed (good)"
                   : "left-skewed (tail risk)"}
                 positive={(skew ?? 0) >= 0} />
        <KpiCard title="Excess kurtosis" value={kurt != null ? fmtNum(kurt) : "—"}
                 sub={kurt == null ? "—"
                   : kurt > 1 ? "fat tails vs Normal"
                   : kurt < -1 ? "thin tails"
                   : "near Normal"}
                 positive={(kurt ?? 0) < 1} />
        <KpiCard title="Tail ratio" value={tail != null ? fmtNum(tail) : "—"}
                 sub=">1 = right-fat (good)"
                 positive={(tail ?? 0) >= 1} />
        <KpiCard title="Sample size" value={fmtInt(n)}
                 sub={n < 30 ? "⚠ small sample" : "n ≥ 30"} />
      </div>

      <div className="rounded-xl border border-line bg-bg-panel/40 p-4 text-xs text-muted space-y-1.5">
        <div className="text-text font-semibold">How to read this</div>
        <div>· Bars are your actual per-trade equity-return distribution. The blue curve is Normal(μ, σ) — what a Gaussian with the same mean and std would predict.</div>
        <div>· <span className="text-text">Skewness</span> &gt; 0 → long right tail (occasional big winners). &lt; 0 → long left tail (occasional big losers).</div>
        <div>· <span className="text-text">Excess kurtosis</span> &gt; 0 → fatter tails than Normal — extreme outcomes happen more often. Positive skew + fat tails is ideal; negative skew + fat tails is dangerous.</div>
        <div>· If the histogram visibly diverges from the blue curve, metrics that assume Normal returns (Sharpe, prob-of-ruin) may overstate quality.</div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// T-TEST — statistical significance of average trade vs zero
// ---------------------------------------------------------------------------

function TTestTab({ result }) {
  const di = result?.analytics?.advanced?.distribution;
  const ts = result?.analytics?.advanced?.trade_stats;
  if (!di) {
    return (
      <div className="rounded-xl border border-line bg-bg-panel/60 p-6 text-sm text-muted text-center">
        No T-test data available. Re-run the backtest to populate.
      </div>
    );
  }

  const sig = di.significance;
  const sigTone = sig === "significant" ? "text-profit"
    : sig === "marginal" ? "text-amber-400"
    : "text-loss";
  const sigLabel = sig === "significant" ? "Significant — edge is real (p < 0.01)"
    : sig === "marginal" ? "Marginal — suggestive but not conclusive (p < 0.05)"
    : "Not significant — indistinguishable from noise";

  // Map p-value to [0, 1] on a log scale [1e-6 .. 1]. Lower p = further left.
  const p = di.t_pvalue;
  const pLog = p == null || !Number.isFinite(p) || p <= 0
    ? null
    : Math.max(0, Math.min(1, (Math.log10(Math.max(p, 1e-6)) + 6) / 6));
  const thr01 = (Math.log10(0.01) + 6) / 6;
  const thr05 = (Math.log10(0.05) + 6) / 6;

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-line bg-bg-panel/60 p-6">
        <div className="text-[10px] uppercase tracking-wider text-muted mb-1">
          One-sample T-test · H₁: mean trade return &gt; 0
        </div>
        <div className={`text-2xl font-mono ${sigTone}`}>{sigLabel}</div>
        <div className="text-xs text-muted mt-1">
          Tests whether the mean per-trade return is statistically greater than zero, against the null hypothesis that it's ≤ 0.
        </div>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-3">
        <KpiCard title="T-statistic" value={di.t_stat != null ? fmtNum(di.t_stat) : "—"}
                 sub="higher = stronger evidence of edge"
                 positive={(di.t_stat ?? 0) > 0} />
        <KpiCard title="P-value" value={fmtTinyProb(p)}
                 sub={sig === "significant" ? "< 0.01" : sig === "marginal" ? "0.01 ≤ p < 0.05" : "≥ 0.05"}
                 positive={sig === "significant"} />
        <KpiCard title="Sample size" value={fmtInt(di.n_trades)}
                 sub={di.n_trades < 30 ? "⚠ small sample (n < 30)" : "n ≥ 30, CLT valid"} />
        <KpiCard title="Mean trade" value={fmtUsd(ts?.expectancy_dollars)}
                 sub={ts?.expectancy_R != null ? `${fmtNum(ts.expectancy_R)} R per trade` : "expectancy per trade"}
                 positive={(ts?.expectancy_dollars ?? 0) >= 0} />
        <KpiCard title="Prob. of ruin" value={di.prob_ruin != null ? fmtPct(di.prob_ruin * 100, false) : "—"}
                 sub="simplified gambler's-ruin estimate"
                 positive={di.prob_ruin != null ? di.prob_ruin < 0.05 : null} />
      </div>

      {pLog != null && (
        <div className="rounded-xl border border-line bg-bg-panel/60 p-4">
          <div className="text-[10px] uppercase tracking-wider text-muted mb-6">
            P-value on log scale (lower is better)
          </div>
          <div className="relative h-10 mx-2 mb-6">
            <div className="absolute inset-0 rounded-md"
                 style={{
                   background: "linear-gradient(to right, rgba(34,197,94,0.5), rgba(245,158,11,0.4) 50%, rgba(239,68,68,0.5))",
                 }} />
            {[
              { label: "0.01", left: thr01 * 100 },
              { label: "0.05", left: thr05 * 100 },
            ].map((t) => (
              <div key={t.label} className="absolute top-0 bottom-0 border-l border-dashed border-white/50"
                   style={{ left: `${t.left}%` }}>
                <span className="absolute -top-5 -translate-x-1/2 text-[10px] text-muted font-mono">
                  p={t.label}
                </span>
              </div>
            ))}
            <div className="absolute top-0 bottom-0 w-0.5 bg-white"
                 style={{ left: `${pLog * 100}%` }}>
              <span className={`absolute -bottom-5 -translate-x-1/2 text-[10px] font-mono ${sigTone}`}>
                {fmtTinyProb(p)}
              </span>
            </div>
          </div>
          <div className="flex justify-between text-[10px] text-muted font-mono">
            <span>← strong evidence of edge</span>
            <span>indistinguishable from noise →</span>
          </div>
        </div>
      )}

      <div className="rounded-xl border border-line bg-bg-panel/40 p-4 text-xs text-muted space-y-1.5">
        <div className="text-text font-semibold">How to read this</div>
        <div>· The <span className="text-text">T-statistic</span> measures how many standard errors the mean trade is above zero. Larger = stronger evidence.</div>
        <div>· The <span className="text-text">P-value</span> is the probability of seeing this result by chance if your true edge were zero. Lower = more confidence.</div>
        <div>· P &lt; 0.01 → reject the "no edge" hypothesis at 99% confidence. P &lt; 0.05 → 95% confidence.</div>
        <div>· This test assumes trades are independent. Heavy autocorrelation (overlapping holds, pyramided exits) inflates significance — interpret with caution and cross-check with the Permutation Test.</div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// TRADE QUALITY — win/loss profile, streaks, expectancy, concentration
// ---------------------------------------------------------------------------

function TradeQualityTab({ result }) {
  const ts = result?.analytics?.advanced?.trade_stats;
  const streaks = result?.analytics?.streaks;
  const a = result?.analytics;
  const s = result?.stats;

  const durStats = useMemo(() => {
    const ds = (result?.trades || []).map((t) => Number(t.duration_min) || 0).filter((d) => d > 0);
    if (ds.length === 0) return null;
    const sorted = [...ds].sort((x, y) => x - y);
    const avg = ds.reduce((acc, v) => acc + v, 0) / ds.length;
    const median = sorted[Math.floor(sorted.length / 2)];
    return { avg, median, min: sorted[0], max: sorted[sorted.length - 1] };
  }, [result]);

  if (!ts || !s) {
    return (
      <div className="rounded-xl border border-line bg-bg-panel/60 p-6 text-sm text-muted text-center">
        No trade-quality data available. Re-run the backtest to populate.
      </div>
    );
  }

  const wr = (s.win_rate ?? 0) * 100;
  const payoff = ts.payoff_ratio;
  // Kelly: f* = (p·R − (1−p)) / R, where p = win rate, R = payoff ratio.
  const kelly = payoff != null && payoff > 0
    ? ((s.win_rate * payoff - (1 - s.win_rate)) / payoff)
    : null;

  const exp = ts.expectancy_dollars ?? 0;
  const luck = ts.luck_dependent_wins || ts.luck_dependent_losses;
  const verdict = exp <= 0
    ? "Negative expectancy — strategy loses money on average"
    : luck
      ? "Profitable but luck-dependent — a few outliers carry the result"
      : payoff != null && payoff < 1 && wr < 50
        ? "Marginal — small payoff with sub-50% win rate"
        : "Healthy — broad-based edge across many trades";
  const verdictTone = exp <= 0 ? "text-loss"
    : luck ? "text-amber-400"
    : "text-profit";

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-line bg-bg-panel/60 p-6">
        <div className="text-[10px] uppercase tracking-wider text-muted mb-1">
          Trade Quality · win/loss profile and edge concentration
        </div>
        <div className={`text-2xl font-mono ${verdictTone}`}>{verdict}</div>
        <div className="text-xs text-muted mt-1 font-mono">
          {fmtInt(ts.n_winners)} winners · {fmtInt(ts.n_losers)} losers · expectancy {fmtUsd(exp)} per trade
        </div>
      </div>

      <Section title="Win / Loss Profile" hint="The basic mechanics of how the strategy makes (or loses) money.">
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <KpiCard title="Win rate" value={`${fmtNum(wr)}%`}
                   sub={`${fmtInt(ts.n_winners)}W / ${fmtInt(ts.n_losers)}L`}
                   positive={wr >= 50} />
          <KpiCard title="Payoff ratio" value={payoff != null ? `${fmtNum(payoff)}×` : "—"}
                   sub="avg win / |avg loss|"
                   positive={(payoff ?? 0) >= 1} />
          <KpiCard title="Avg win" value={fmtUsd(ts.avg_win)} sub="per winning trade" positive />
          <KpiCard title="Avg loss" value={fmtUsd(ts.avg_loss)} sub="per losing trade" positive={false} />
          <KpiCard title="Expectancy" value={fmtUsd(exp)}
                   sub={ts.expectancy_R != null ? `${fmtNum(ts.expectancy_R)} R per trade` : "per trade"}
                   positive={exp >= 0} />
          <KpiCard title="Profit factor" value={s.profit_factor == null ? "∞" : fmtNum(s.profit_factor)}
                   sub="gross profit / gross loss"
                   positive={(s.profit_factor ?? 0) >= 1.5} />
          <KpiCard title="Kelly fraction" value={kelly != null ? `${fmtNum(kelly * 100)}%` : "—"}
                   sub="optimal risk per trade"
                   positive={(kelly ?? 0) > 0} />
          <KpiCard title="Total trades" value={fmtInt(s.trades)} sub="sample size" />
          <KpiCard title="SQN" value={ts.sqn != null ? fmtNum(ts.sqn) : "—"}
                   sub="System Quality Number (Van Tharp)"
                   positive={ts.sqn != null && ts.sqn >= 1.6} />
          <KpiCard title="Geometric Mean Return" value={ts.geometric_mean_return_pct != null ? fmtPct(ts.geometric_mean_return_pct) : "—"}
                   sub="per-trade compounded avg"
                   positive={ts.geometric_mean_return_pct != null && ts.geometric_mean_return_pct >= 0} />
        </div>
      </Section>

      <Section title="Streaks & Extremes" hint="How bad can losing runs get? What does the best (and worst) single trade look like?">
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <KpiCard title="Max win streak" value={fmtInt(streaks?.max_win_streak)}
                   sub="consecutive winning trades" positive />
          <KpiCard title="Max loss streak" value={fmtInt(streaks?.max_loss_streak)}
                   sub="consecutive losing trades" positive={false} />
          <KpiCard title="Best trade"
                   value={a?.best_trade ? fmtUsd(a.best_trade.pnl_dollars) : "—"}
                   sub={a?.best_trade ? `${fmtPct(a.best_trade.pnl_pct_equity ?? a.best_trade.pnl_pct)} of capital` : ""}
                   positive />
          <KpiCard title="Worst trade"
                   value={a?.worst_trade ? fmtUsd(a.worst_trade.pnl_dollars) : "—"}
                   sub={a?.worst_trade ? `${fmtPct(a.worst_trade.pnl_pct_equity ?? a.worst_trade.pnl_pct)} of capital` : ""}
                   positive={false} />
          <KpiCard title="Max Consec. Loss ($)"
                   value={ts.max_consec_loss_dollars != null ? fmtUsd(ts.max_consec_loss_dollars) : "—"}
                   sub="dollar damage of worst loss streak"
                   positive={false} />
        </div>
      </Section>

      <Section title="Edge Concentration" hint="Is the edge broad, or carried by a few lucky outliers?">
        <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
          <KpiCard title="Top-10 winners share"
                   value={ts.top10_winners_share != null ? `${fmtNum(ts.top10_winners_share * 100)}%` : "—"}
                   sub={ts.luck_dependent_wins ? "⚠ heavy luck dependency" : "of gross profit"}
                   positive={ts.luck_dependent_wins === false} />
          <KpiCard title="Top-10 losers share"
                   value={ts.top10_losers_share != null ? `${fmtNum(ts.top10_losers_share * 100)}%` : "—"}
                   sub={ts.luck_dependent_losses ? "⚠ concentrated tail risk" : "of gross loss"}
                   positive={ts.luck_dependent_losses === false} />
          <KpiCard title="Gross profit / loss"
                   value={`${fmtUsd(s.gross_profit)} / ${fmtUsd(-s.gross_loss)}`}
                   sub={`PF ${s.profit_factor == null ? "∞" : fmtNum(s.profit_factor)}`} />
        </div>
      </Section>

      {durStats && (
        <Section title="Trade Duration" hint="How long do trades typically stay open?">
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <KpiCard title="Median duration" value={fmtDurationMin(durStats.median)} sub="typical trade length" />
            <KpiCard title="Avg duration"    value={fmtDurationMin(durStats.avg)}    sub="across all trades" />
            <KpiCard title="Shortest"        value={fmtDurationMin(durStats.min)} />
            <KpiCard title="Longest"         value={fmtDurationMin(durStats.max)} />
          </div>
          {(a?.distribution_duration_min || []).length > 0 && (
            <div className="mt-3">
              <DistributionPanel
                title="Trade Duration histogram"
                bins={a.distribution_duration_min}
                formatBin={(b) => `${fmtInt(b.bin_lo)}…${fmtInt(b.bin_hi)} min`}
              />
            </div>
          )}
          <div className="mt-3">
            <HoldTimeSplit trades={result?.trades} />
          </div>
        </Section>
      )}

      <div className="rounded-xl border border-line bg-bg-panel/40 p-4 text-xs text-muted space-y-1.5">
        <div className="text-text font-semibold">How to read this</div>
        <div>· <span className="text-text">Expectancy</span> is the average $ outcome per trade. Multiply by trade frequency to estimate annual return.</div>
        <div>· <span className="text-text">Top-10 share</span> &gt; 50% means a handful of trades carried most of the P&amp;L. Red flag — replication depends on rare events.</div>
        <div>· <span className="text-text">Kelly fraction</span> is the theoretically-optimal risk per trade given your win rate and payoff. Many practitioners use ¼-Kelly to reduce drawdowns.</div>
        <div>· A healthy strategy has positive expectancy AND broad participation — many small winners, not one giant outlier.</div>
      </div>
    </div>
  );
}

function fmtDurationMin(mins) {
  if (mins == null || !Number.isFinite(mins)) return "—";
  if (mins < 60) return `${fmtNum(mins)} min`;
  if (mins < 1440) return `${fmtNum(mins / 60)} hr`;
  return `${fmtNum(mins / 1440)} days`;
}

// ---------------------------------------------------------------------------
// ADVANCED — adversarial quant metrics (edge, significance, robustness)
// ---------------------------------------------------------------------------

function AdvancedTab({ result }) {
  const adv = result?.analytics?.advanced;

  // Rolling 20-trade Sharpe and Win Rate — computed from the trades list.
  const rolledMetrics = useMemo(() => {
    const trades = [...(result?.trades ?? [])].sort((a, b) => a.exit_time - b.exit_time);
    if (trades.length < 25) return null;
    const W = 20;
    const sharpePoints = [];
    const winRatePoints = [];
    for (let i = W; i <= trades.length; i++) {
      const window = trades.slice(i - W, i);
      const rets = window.map((t) => t.pnl_pct_equity ?? 0);
      const mean = rets.reduce((a, b) => a + b, 0) / W;
      const variance = rets.reduce((a, b) => a + (b - mean) ** 2, 0) / (W - 1);
      const std = Math.sqrt(variance);
      sharpePoints.push({ i, value: std > 0 ? mean / std : 0 });
      winRatePoints.push({ i, value: (window.filter((t) => t.win).length / W) * 100 });
    }
    return { sharpePoints, winRatePoints };
  }, [result?.trades]);

  if (!adv) {
    return (
      <div className="rounded-xl border border-line bg-bg-panel/60 p-6 text-sm text-muted text-center">
        No advanced metrics in this result. Re-run the backtest to populate.
      </div>
    );
  }

  const ra = adv.risk_adjusted || {};
  const dd = adv.drawdown || {};
  const di = adv.distribution || {};
  const edge = adv.edge;
  const rob = adv.robustness;
  const overallWinRate = (result?.stats?.win_rate ?? 0) * 100;

  return (
    <div className="space-y-4">
      {/* Risk-adjusted return metrics */}
      <Section title="Risk-Adjusted Returns"
               hint="How much return per unit of pain? Multiple lenses on the same equity curve.">
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-3">
          <KpiCard title="CAGR" value={`${fmtNum(ra.cagr_pct)}%`}
                   sub="compound annual" positive={(ra.cagr_pct ?? 0) >= 0} />
          <KpiCard title="Sortino" value={ra.sortino != null ? fmtNum(ra.sortino) : "—"}
                   sub="downside-only volatility" positive={(ra.sortino ?? 0) >= 1} />
          <KpiCard title="Calmar / MAR" value={ra.calmar != null ? fmtNum(ra.calmar) : "—"}
                   sub="CAGR / max DD" positive={(ra.calmar ?? 0) >= 0.5} />
          <KpiCard title="Omega" value={ra.omega != null ? fmtNum(ra.omega) : "—"}
                   sub="gains / losses (τ=0)" positive={(ra.omega ?? 0) >= 1} />
          <KpiCard title="Gain-to-Pain" value={ra.gain_to_pain != null ? fmtNum(ra.gain_to_pain) : "—"}
                   sub="Σ positive / |Σ negative|" positive={(ra.gain_to_pain ?? 0) >= 1.5} />
          <KpiCard title="K-Ratio" value={ra.k_ratio != null ? fmtNum(ra.k_ratio) : "—"}
                   sub="equity curve smoothness" positive={(ra.k_ratio ?? 0) >= 0} />
          <KpiCard title="Ulcer Index" value={dd.ulcer_index != null ? fmtNum(dd.ulcer_index) : "—"}
                   sub="RMS drawdown depth %" positive={false} />
          <KpiCard title="Pain Ratio" value={dd.pain_ratio != null ? fmtNum(dd.pain_ratio) : "—"}
                   sub="CAGR / Ulcer" positive={(dd.pain_ratio ?? 0) >= 0} />
        </div>
      </Section>

      {/* Tail risk: VaR + CVaR */}
      {(di.var_95_pct != null || di.cvar_95_pct != null) && (
        <Section title="Tail Risk"
                 hint="How bad does the worst 5% of trades look? VaR is the threshold; CVaR (Expected Shortfall) is the average of returns below it.">
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <KpiCard title="VaR 95%" value={di.var_95_pct != null ? fmtPct(di.var_95_pct) : "—"}
                     sub="5th-pct per-trade equity return" positive={false} />
            <KpiCard title="CVaR 95%" value={di.cvar_95_pct != null ? fmtPct(di.cvar_95_pct) : "—"}
                     sub="mean return below VaR (Exp. Shortfall)" positive={false} />
          </div>
        </Section>
      )}

      {/* MAE / MFE edge analysis */}
      {edge && (
        <Section title="Maximum Adverse / Favorable Excursion"
                 hint="How deep did winning trades dip before working? How much profit did losers leave on the table?">
          <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
            <KpiCard title="Avg MAE" value={`${fmtNum(edge.avg_mae_pct)}%`}
                     sub="worst intra-trade adverse move" positive={false} />
            <KpiCard title="Avg MFE" value={`${fmtNum(edge.avg_mfe_pct)}%`}
                     sub="best intra-trade favorable move" positive />
            <KpiCard title="Convexity" value={edge.convexity != null ? `${fmtNum(edge.convexity)}×` : "—"}
                     sub="MFE / |MAE| ratio"
                     positive={(edge.convexity ?? 0) >= 1.5} />
          </div>
        </Section>
      )}

      {/* Robustness — only when WF result is loaded */}
      {rob && (
        <Section title="Robustness (Walk-Forward)"
                 hint="Does the strategy survive parameter drift and out-of-sample testing?">
          <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-5 gap-3">
            <KpiCard title="Parameter stability"
                     value={rob.parameter_stability_score != null ? `${fmtNum(rob.parameter_stability_score * 100)}%` : "—"}
                     sub="flatness of top-decile params"
                     positive={(rob.parameter_stability_score ?? 0) >= 0.5} />
            <KpiCard title="Deflated Sharpe prob"
                     value={rob.deflated_sharpe_probability != null ? `${fmtNum(rob.deflated_sharpe_probability * 100)}%` : "—"}
                     sub="P(best Sharpe > null)"
                     positive={(rob.deflated_sharpe_probability ?? 0) >= 0.95} />
            <KpiCard title="Walk-Forward Efficiency"
                     value={rob.walk_forward_efficiency != null ? `${fmtNum(rob.walk_forward_efficiency)}×` : "—"}
                     sub="median OOS / IS"
                     positive={(rob.walk_forward_efficiency ?? 0) >= 0.5} />
            {/* pct_windows_positive_oos arrives already as a 0–100 percentage */}
            <KpiCard title="OOS positive windows"
                     value={rob.pct_windows_positive_oos != null ? `${fmtNum(rob.pct_windows_positive_oos)}%` : "—"}
                     sub={`${fmtInt(rob.n_windows)} windows`}
                     positive={(rob.pct_windows_positive_oos ?? 0) >= 50} />
            <KpiCard title="Trials evaluated" value={fmtInt(rob.n_trials)}
                     sub="across all windows" />
          </div>
        </Section>
      )}

      {/* Rolling Stability — 20-trade rolling Sharpe + Win Rate */}
      {rolledMetrics && (
        <Section title="Rolling Stability (20-trade window)"
                 hint="Is the edge consistent over time, or concentrated in a few periods? Flat/rising lines suggest stable performance; large swings indicate regime sensitivity.">
          <RollingMiniChart
            label="Rolling Sharpe (per-trade, non-annualized)"
            points={rolledMetrics.sharpePoints}
            refLine={0}
            colorPos="rgba(52,211,153,0.8)"
            colorNeg="rgba(248,113,113,0.8)"
            formatY={(v) => fmtNum(v)}
          />
          <RollingMiniChart
            label={`Rolling Win Rate % (overall ${fmtNum(overallWinRate)}%)`}
            points={rolledMetrics.winRatePoints}
            refLine={overallWinRate}
            colorPos="rgba(99,179,237,0.8)"
            colorNeg="rgba(99,179,237,0.8)"
            formatY={(v) => `${fmtNum(v)}%`}
          />
        </Section>
      )}
    </div>
  );
}

function RollingMiniChart({ label, points, refLine, colorPos, colorNeg, formatY }) {
  const W = 480, H = 110;
  const pad = { l: 42, r: 10, t: 8, b: 20 };
  const iW = W - pad.l - pad.r;
  const iH = H - pad.t - pad.b;

  if (!points || points.length < 2) return null;

  const vals = points.map((p) => p.value);
  const yMin = Math.min(...vals, refLine) * (Math.min(...vals) < 0 ? 1.1 : 0.9);
  const yMax = Math.max(...vals, refLine) * (Math.max(...vals) > 0 ? 1.1 : 0.9);
  const yRange = yMax - yMin || 1;

  const xOf = (i) => pad.l + ((i - points[0].i) / (points[points.length - 1].i - points[0].i || 1)) * iW;
  const yOf = (v) => pad.t + (1 - (v - yMin) / yRange) * iH;

  let path = "";
  for (let k = 0; k < points.length; k++) {
    path += (k === 0 ? "M" : "L") + xOf(points[k].i).toFixed(1) + "," + yOf(points[k].value).toFixed(1);
  }

  const refY = yOf(refLine).toFixed(1);

  const yTicks = [yMin, (yMin + yMax) / 2, yMax];

  return (
    <div className="mt-3 rounded-lg border border-line/50 bg-bg-elev/30 p-3">
      <div className="text-[10px] uppercase tracking-wider text-muted mb-1">{label}</div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full block" style={{ height: H }}>
        {/* ref line */}
        <line x1={pad.l} x2={W - pad.r} y1={refY} y2={refY}
              stroke="rgba(255,255,255,0.15)" strokeWidth="1" strokeDasharray="4,3" />
        {/* y ticks */}
        {yTicks.map((v, i) => (
          <text key={i} x={pad.l - 4} y={yOf(v) + 3.5}
                textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">{formatY(v)}</text>
        ))}
        {/* x labels: first and last trade */}
        <text x={pad.l} y={H - 4} textAnchor="start" fontSize="8" fill="rgba(150,150,170,0.7)">
          trade {points[0].i}
        </text>
        <text x={W - pad.r} y={H - 4} textAnchor="end" fontSize="8" fill="rgba(150,150,170,0.7)">
          trade {points[points.length - 1].i}
        </text>
        {/* line */}
        <path d={path} fill="none" stroke={colorPos} strokeWidth="1.5" />
      </svg>
    </div>
  );
}

function fmtTinyProb(v) {
  // Format a probability cleanly. Avoids scientific notation in the UI for
  // values that are still readable as decimals; collapses negligibly-small
  // values to "≈ 0".
  if (v == null || !Number.isFinite(v)) return "—";
  if (v === 0) return "0";
  if (v < 1e-6) return "≈ 0";
  if (v < 1e-4) return "< 0.0001";
  if (v < 0.01)  return v.toFixed(4);
  if (v < 1)     return v.toFixed(3);
  return v.toFixed(2);
}

// Parse "15m" / "1h" / "4h" / "1d" → seconds per bar.
function tfSeconds(tf) {
  const m = String(tf || "").match(/^(\d+)([smhd])$/i);
  if (!m) return 0;
  const n = parseInt(m[1], 10);
  const u = m[2].toLowerCase();
  return n * ({ s: 1, m: 60, h: 3600, d: 86400 }[u] || 0);
}

// Render a bar count as a human duration based on the result's timeframe.
function fmtBarsDuration(bars, tf) {
  if (bars == null || !Number.isFinite(bars)) return "—";
  const sec = bars * tfSeconds(tf);
  if (!sec) return `${fmtInt(bars)} bars`;
  const days = sec / 86400;
  let primary;
  if (days < 1)        primary = `${fmtNum(sec / 3600)} hr`;
  else if (days < 14)  primary = `${fmtNum(days)} days`;
  else if (days < 70)  primary = `${fmtNum(days / 7)} weeks`;
  else if (days < 730) primary = `${fmtNum(days / 30.44)} months`;
  else                 primary = `${fmtNum(days / 365.25)} yrs`;
  return `${primary} (${fmtInt(bars)} bars)`;
}

// ---------------------------------------------------------------------------
// TRADES
// ---------------------------------------------------------------------------

function TradesTab({ result }) {
  const [sortBy, setSortBy] = useState("entry_time");
  const [dir, setDir] = useState("desc");
  const trades = useMemo(() => {
    const t = [...(result.trades || [])];
    t.sort((a, b) => {
      const va = a[sortBy], vb = b[sortBy];
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      return (va > vb ? 1 : va < vb ? -1 : 0) * (dir === "desc" ? -1 : 1);
    });
    return t;
  }, [result, sortBy, dir]);

  const flip = (k) => {
    if (sortBy === k) setDir(dir === "asc" ? "desc" : "asc");
    else { setSortBy(k); setDir("desc"); }
  };

  const Th = ({ k, children, right = false }) => (
    <th
      onClick={() => flip(k)}
      className={`px-3 py-2 cursor-pointer select-none ${right ? "text-right" : "text-left"} hover:text-text`}
    >
      {children}{sortBy === k && <span className="ml-1 text-[9px]">{dir === "asc" ? "▲" : "▼"}</span>}
    </th>
  );

  const tradeCount = (result.trades || []).length;

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <div className="text-xs text-muted font-mono">
          {fmtInt(tradeCount)} trade{tradeCount === 1 ? "" : "s"}
        </div>
        <button
          onClick={() => downloadTradesCsv(result)}
          disabled={tradeCount === 0}
          className="px-3 py-1.5 text-xs rounded-md bg-accent-grad text-white disabled:opacity-40 disabled:cursor-not-allowed hover:brightness-110 transition"
          title="Export trades to CSV (TradingView format)"
        >
          ⬇ Export CSV
        </button>
      </div>

    <div className="rounded-xl border border-line bg-bg-panel/60 overflow-hidden">
      <div className="overflow-x-auto max-h-[70vh]">
        <table className="w-full text-xs">
          <thead className="text-[10px] uppercase tracking-wider text-muted bg-bg-elev/40 sticky top-0">
            <tr>
              <Th k="entry_time">Entry</Th>
              <Th k="exit_time">Exit</Th>
              <Th k="side">Side</Th>
              <Th k="entry_price" right>Entry $</Th>
              <Th k="exit_price"  right>Exit $</Th>
              <Th k="duration_min" right>Duration (min)</Th>
              <Th k="pnl_pct" right>PnL %</Th>
              <Th k="pnl_dollars" right>PnL $</Th>
              <Th k="mae_pct" right>MAE %</Th>
              <Th k="mfe_pct" right>MFE %</Th>
              <Th k="fees" right>Fees</Th>
            </tr>
          </thead>
          <tbody className="font-mono">
            {trades.length === 0 && (
              <tr><td colSpan={11} className="px-3 py-6 text-center text-muted">no trades</td></tr>
            )}
            {trades.map((t, i) => (
              <tr key={i} className="border-t border-line/40 hover:bg-bg-elev/30">
                <td className="px-3 py-1.5 text-muted">{fmtTime(t.entry_time)}</td>
                <td className="px-3 py-1.5 text-muted">{fmtTime(t.exit_time)}</td>
                <td className={`px-3 py-1.5 ${t.side === "long" ? "text-profit" : "text-loss"}`}>{t.side}</td>
                <td className="px-3 py-1.5 text-right">{fmtNum(t.entry_price)}</td>
                <td className="px-3 py-1.5 text-right">{fmtNum(t.exit_price)}</td>
                <td className="px-3 py-1.5 text-right">{fmtInt(t.duration_min)}</td>
                <td className={`px-3 py-1.5 text-right ${t.pnl_pct >= 0 ? "text-profit" : "text-loss"}`}>{fmtPct(t.pnl_pct)}</td>
                <td className={`px-3 py-1.5 text-right ${t.pnl_dollars >= 0 ? "text-profit" : "text-loss"}`}>{fmtUsd(t.pnl_dollars)}</td>
                <td className="px-3 py-1.5 text-right text-loss/80">{t.mae_pct != null ? fmtNum(t.mae_pct) : "—"}</td>
                <td className="px-3 py-1.5 text-right text-profit/80">{t.mfe_pct != null ? fmtNum(t.mfe_pct) : "—"}</td>
                <td className="px-3 py-1.5 text-right text-muted">{fmtUsd(t.fees)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// AI ANALYSIS — per-section Claude analysis (Haiku)
// ---------------------------------------------------------------------------

const AI_SECTIONS = [
  { id: "overview",     label: "Overview",     hint: "Headline stats — did it work?" },
  { id: "sessions",     label: "Sessions",     hint: "Which trading sessions carry the result?" },
  { id: "heatmap",      label: "Heatmap",      hint: "Hour × weekday PnL patterns." },
  { id: "monthly",      label: "Monthly",      hint: "Monthly stability and outliers." },
  { id: "drawdown",     label: "Drawdown",     hint: "DD shape, recovery, psychological load." },
  { id: "distribution", label: "Distribution & Stats", hint: "Gaussian fit, t-test, trade-quality concentration." },
  { id: "advanced",     label: "Risk & Robustness",    hint: "Risk-adjusted returns, MAE/MFE, walk-forward." },
  { id: "trades",       label: "Trades",       hint: "Best/worst sample + MAE/MFE patterns." },
];

function AITab({ result }) {
  // Cache analyses per section so flipping back and forth doesn't re-spend.
  const [byId, setById] = useState({});         // { [section]: {text, model, usage} }
  const [loadingId, setLoadingId] = useState(null);
  const [errorId, setErrorId] = useState(null);
  const [selected, setSelected] = useState("overview");

  async function runSection(id) {
    setLoadingId(id); setErrorId(null);
    try {
      const data = await aiAnalyzeBacktestSection(result, id);
      setById((m) => ({ ...m, [id]: data }));
    } catch (e) {
      setErrorId(id);
      setById((m) => ({ ...m, [id]: { error: e?.response?.data?.error || e.message || "AI analysis failed" } }));
    } finally {
      setLoadingId(null);
    }
  }

  async function runAll() {
    for (const sec of AI_SECTIONS) {
      // Skip sections we already have (and didn't error).
      if (byId[sec.id] && !byId[sec.id].error) continue;
      await runSection(sec.id);
    }
  }

  const current = byId[selected];

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-accent-blue/30 bg-accent-blue/5 p-4 space-y-3">
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div>
            <div className="text-[10px] uppercase tracking-wider text-accent-blue">AI Analysis · Claude Haiku 4.5</div>
            <div className="text-xs text-muted mt-0.5">
              Each section gives a focused 2–4 paragraph read of that tab's data. Pick one, or run them all.
            </div>
          </div>
          <button onClick={runAll} disabled={loadingId != null}
            className="px-4 py-2 rounded-md bg-accent-grad text-white text-sm font-semibold disabled:opacity-50">
            {loadingId ? `Running ${loadingId}…` : "Run all sections"}
          </button>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
          {AI_SECTIONS.map((sec) => {
            const has = byId[sec.id] && !byId[sec.id].error;
            const err = byId[sec.id] && byId[sec.id].error;
            const isLoading = loadingId === sec.id;
            const isSelected = selected === sec.id;
            return (
              <button key={sec.id}
                onClick={() => { setSelected(sec.id); if (!has && !isLoading) runSection(sec.id); }}
                disabled={isLoading}
                className={`text-left px-3 py-2 rounded-md border text-xs transition ${
                  isSelected
                    ? "border-accent-blue bg-accent-blue/10 text-text"
                    : "border-line bg-bg-elev/30 text-muted hover:text-text hover:border-accent-blue/40"
                }`}
                title={sec.hint}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-text">{sec.label}</span>
                  <span className="text-[10px] font-mono">
                    {isLoading ? "…" : has ? "✓" : err ? "✗" : ""}
                  </span>
                </div>
                <div className="text-[10px] text-muted/80 mt-0.5">{sec.hint}</div>
              </button>
            );
          })}
        </div>
      </div>

      <div className="rounded-xl border border-line bg-bg-panel/60 p-5 min-h-[200px]">
        <div className="flex items-center justify-between mb-3">
          <div className="text-sm font-semibold text-text">
            {AI_SECTIONS.find((s) => s.id === selected)?.label} — Analysis
          </div>
          {current && !current.error && (
            <button onClick={() => runSection(selected)} disabled={loadingId === selected}
              className="text-[11px] text-accent-blue hover:underline disabled:opacity-50">
              Re-run
            </button>
          )}
        </div>

        {loadingId === selected && (
          <div className="text-xs text-muted font-mono">
            Claude Haiku is analyzing — usually 5–10s…
          </div>
        )}

        {!current && loadingId !== selected && (
          <div className="text-sm text-muted">
            Click a section above to generate analysis.
          </div>
        )}

        {current?.error && (
          <div className="text-sm text-loss font-mono">{current.error}</div>
        )}

        {current?.text && (
          <div className="space-y-2 text-sm text-text leading-relaxed whitespace-pre-wrap">
            {current.text}
          </div>
        )}

        {current?.usage && (
          <div className="text-[10px] text-muted font-mono pt-3 mt-3 border-t border-line/30">
            {current.model} · in {current.usage.input_tokens}t · out {current.usage.output_tokens}t
            {current.usage.cache_read_input_tokens > 0 && ` · cache hit ${current.usage.cache_read_input_tokens}t`}
          </div>
        )}
      </div>
    </div>
  );
}
