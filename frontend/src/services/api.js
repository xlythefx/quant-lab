import axios from "axios";

const baseURL = import.meta.env.DEV ? "http://localhost:6173" : "";

export const api = axios.create({
  baseURL,
  timeout: 120_000, // backtest prepare can take ~60s on cold cache
});

export async function getSymbols() {
  const { data } = await api.get("/api/symbols");
  return data;
}

export async function getOHLCV({ symbol, timeframe, mode = "backtest", limit = 500, broker }) {
  const { data } = await api.get("/api/ohlcv", {
    params: { symbol, timeframe, mode, limit, broker },
  });
  return data.candles;
}

export async function getBacktestSeed({ symbol, timeframe, limit = 1500, broker }) {
  // Returns history slice ending at the same row BacktestStream will
  // replay from — guarantees timestamps line up so update() can append.
  const { data } = await api.get("/api/backtest/seed", {
    params: { symbol, timeframe, limit, broker },
  });
  return data; // {candles, start_index, start_time, total_rows}
}

export async function prepareBacktest({ symbol, timeframe, broker }) {
  const { data } = await api.post("/api/backtest/prepare", { symbol, timeframe, broker }, {
    timeout: 900_000, // 1m downloads can take several minutes on cold cache
  });
  return data;
}

export async function listDatasets() {
  const { data } = await api.get("/api/datasets");
  return data.datasets;
}

export async function downloadDataset({ symbols, timeframes, start, end, sid, jobId, broker = "binance", overwrite = false }) {
  // start/end are 'YYYY-MM-DD' strings; every symbol x timeframe pair downloads
  // one after another in a single background job.
  // overwrite (crypto): replace saved files with a fresh copy instead of filling gaps.
  // Returns immediately with {ok, job_id, ...}; actual progress + terminal
  // state arrive via socket events (download_progress / download_complete /
  // download_cancelled / download_error). broker selects which adapter
  // handles the fetch (binance | dukascopy).
  const { data } = await api.post("/api/datasets/download", {
    symbols, timeframes, start, end, sid, job_id: jobId, broker, overwrite,
  });
  return data;
}

/** Auto-detect (crypto only): per symbol and timeframe, the exchange's
 * first/newest bar, what's already saved, and what a download would fetch +
 * a time estimate. start/end ('YYYY-MM-DD') are optional — omitted means the
 * whole history. A symbol that fails comes back as {symbol, error}. */
export async function probeDataset({ symbols, broker, timeframes, start, end }) {
  const { data } = await api.get("/api/datasets/probe", {
    params: { symbols: symbols.join(","), broker, timeframes: timeframes.join(","), start, end },
    timeout: 300_000, // big batches, and MEXC's first-bar search is ~15 requests per timeframe
  });
  return data;
}

export async function cancelDownload() {
  const { data } = await api.post("/api/datasets/download/cancel");
  return data;
}

export async function getDownloadStatus() {
  const { data } = await api.get("/api/datasets/download/status");
  return data;
}

export async function importCsvDataset({ file, symbol, timeframes, sourceTz = "America/New_York" }) {
  const form = new FormData();
  form.append("file", file);
  form.append("symbol", symbol);
  timeframes.forEach((tf) => form.append("timeframes", tf));
  form.append("source_tz", sourceTz);
  const { data } = await api.post("/api/datasets/import", form, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 120_000,
  });
  return data;
}

export async function deleteDataset({ symbol, timeframe, broker = "binance" }) {
  const { data } = await api.delete("/api/datasets", {
    params: { symbol, timeframe, broker },
  });
  return data;
}

export async function getStrategies() {
  const { data } = await api.get("/api/strategies");
  return data.strategies;
}

/** Hindsight backtest — returns full result {candles, overlays, trades, equity, stats, analytics}. */
export async function runBacktest({ strategy_id, symbol, timeframe, params, start_time, end_time, broker }) {
  const { data } = await api.post("/api/strategies/run", {
    strategy_id, symbol, timeframe, params, start_time, end_time, broker,
  }, { timeout: 900_000 });
  return data;
}

/**
 * Expand a columnar equity curve back into the point objects the whole app
 * expects: {time, equity, value, drawdown, drawdown_dollars}.
 *
 * The backend ships only the two INDEPENDENT columns (time, equity) because
 * the other three are exactly derivable — and shipping them as repeated JSON
 * keys on 221k points × 7 curves was ~206 MB of the old payload. The peak here
 * is a running max seeded at starting capital, which is precisely what
 * portfolio_runner does (PortfolioState.peak_equity / the per-strategy `peak`),
 * so the reconstructed numbers are identical, not approximate.
 */
export function expandEquityCurve(col, startingCapital) {
  if (!col) return [];
  if (Array.isArray(col)) return col;            // already the legacy shape
  const t = col.time || [];
  const e = col.equity || [];
  const sc = Number(startingCapital) || 100000;
  const out = new Array(t.length);
  let peak = sc;
  for (let i = 0; i < t.length; i++) {
    const eq = e[i];
    if (eq > peak) peak = eq;
    out[i] = {
      time: t[i],
      equity: eq,
      value: (eq / sc) * 100,
      drawdown: ((eq - peak) / sc) * 100,
      drawdown_dollars: eq - peak,
    };
  }
  return out;
}

/**
 * Decode the slimmed `columnar_v1` wire shape into the rich in-app shape.
 * A response without `encoding` is already legacy-shaped and passes through,
 * so cached/older payloads keep working.
 */
function decodePortfolio(data) {
  if (!data || data.encoding !== "columnar_v1") return data;
  const sc = data.risk_config?.starting_capital ?? data.stats?.starting_capital ?? 100000;
  data.equity = expandEquityCurve(data.equity, sc);
  for (const blk of Object.values(data.per_strategy || {})) {
    blk.equity = expandEquityCurve(blk.equity, sc);
    // Chart series now arrive from /backtest/chart-data; keep the keys present
    // so components that read `psd.candles`/`psd.overlays` see an empty series
    // rather than undefined.
    blk.candles = blk.candles || [];
    blk.overlays = blk.overlays || [];
  }
  return data;
}

/**
 * Portfolio backtest — accepts 1..N strategies sharing one cash pool.
 * `strategies` is `[{strategy_id, symbol, timeframe, params, priority}]`.
 * Returns `{strategies, risk_config, equity, trades, skipped_signals,
 *           stats, analytics, per_strategy: {sid: {trades, equity, stats,
 *           analytics, spec}}}`.
 *
 * NOTE: per-bar chart data (candles / overlays / regime bands) is NOT in this
 * response — fetch it with `getPortfolioChartData` when a chart is opened.
 */
export async function runPortfolioBacktest({ strategies, start_time, end_time, sid, risk_overrides }) {
  // `sid` (socket id) lets the backend stream live stage/HMM-refit progress back
  // to just this client while the (blocking) run computes. Optional.
  // `risk_overrides` applies per-run cost overrides (e.g. a zero-cost variant for
  // the equity compare) WITHOUT changing the saved Risk Settings.
  const { data } = await api.post("/api/backtest/portfolio", {
    strategies, start_time, end_time, sid, risk_overrides,
  }, { timeout: 900_000 });
  return decodePortfolio(data);
}

/**
 * One asset of a Multi-Asset basket, run on a backend worker process so the
 * page can run several at once. Same response shape as runPortfolioBacktest,
 * but only `per_strategy` is filled, its equity curve is thinned for drawing,
 * and its stats carry `ann_vol_pct` measured on the full curve. `run_id` (the
 * run's start time in ms) lets the backend drop an older run's queued assets.
 */
export async function runMultiAssetBacktest({ strategy, start_time, end_time, run_id }) {
  const { data } = await api.post("/api/backtest/multi-asset", {
    strategies: [strategy], start_time, end_time, run_id,
  }, { timeout: 900_000 });
  return decodePortfolio(data);
}

/**
 * Per-bar chart data for the strategies currently on screen. Same request
 * shape as `runPortfolioBacktest`. Returns
 * `{candles_by_dataset, dataset_key_by_strategy, overlays_by_strategy,
 *   regime_segments_by_strategy}` — candles appear once per dataset, not once
 * per strategy.
 */
export async function getPortfolioChartData({ strategies, start_time, end_time }) {
  const { data } = await api.post("/api/backtest/chart-data", {
    strategies, start_time, end_time,
  }, { timeout: 900_000 });
  return data;
}

export async function getRiskConfig() {
  const { data } = await api.get("/api/risk-config");
  return data;
}

export async function updateRiskConfig(patch) {
  const { data } = await api.put("/api/risk-config", patch);
  return data;
}

// ---------------------------------------------------------------------------
// Walk-Forward Optimization
// ---------------------------------------------------------------------------

export async function startWalkForward(spec) {
  const { data } = await api.post("/api/walkforward/start", spec);
  return data; // {job_id, ok}
}

export async function cancelWalkForward() {
  const { data } = await api.post("/api/walkforward/cancel");
  return data; // {ok}
}

export async function getWalkForwardStatus() {
  const { data } = await api.get("/api/walkforward/status");
  return data;
}

export async function getWalkForwardLastResult() {
  const { data } = await api.get("/api/walkforward/last_result");
  return data.result;
}

/**
 * Equity curves for parameter sets held FIXED — the "See Equity Curve" button
 * on the deploy-candidate card. `sets` is {name: params}; `full_history` names
 * one of them to ALSO run over every cached bar (that span includes the tuning
 * windows, so it is illustrative, not evidence). Returns thinned {time, value}
 * points only — a full-history 1m run is ~1M bars, so the backend never ships
 * candles or trades here.
 */
export async function getWalkForwardCurves(body) {
  const { data } = await api.post("/api/walkforward/curves", body, { timeout: 900_000 });
  return data;
}

// Multi-seed robustness — run the same WFA config across N optimizer seeds.
export async function startWalkForwardRobustness(spec) {
  const { data } = await api.post("/api/walkforward/robustness/start", spec);
  return data; // {job_id, seeds, ok}
}

export async function cancelWalkForwardRobustness() {
  const { data } = await api.post("/api/walkforward/robustness/cancel");
  return data; // {ok}
}

export async function getWalkForwardRobustnessStatus() {
  const { data } = await api.get("/api/walkforward/robustness/status");
  return data;
}

export async function getWalkForwardRobustnessLastResult() {
  const { data } = await api.get("/api/walkforward/robustness/last_result");
  return data.result;
}

// ---------------------------------------------------------------------------
// Grid Search
// ---------------------------------------------------------------------------

export async function startGridSearch(spec) {
  const { data } = await api.post("/api/grid_search/start", spec);
  return data; // {job_id, ok}
}

export async function cancelGridSearch() {
  const { data } = await api.post("/api/grid_search/cancel");
  return data; // {ok}
}

export async function getGridSearchStatus() {
  const { data } = await api.get("/api/grid_search/status");
  return data;
}

export async function getGridSearchLastResult() {
  const { data } = await api.get("/api/grid_search/last_result");
  return data.result;
}

export async function estimateGridSearch(spec) {
  const { data } = await api.post("/api/grid_search/estimate", spec);
  return data; // {combos, projected_seconds, warn, refuse, error?}
}

// ---------------------------------------------------------------------------
// Overnight Run (multi-asset grid / walk-forward batch)
// ---------------------------------------------------------------------------

export async function startOvernightRun(spec) {
  const { data } = await api.post("/api/overnight_run/start", spec);
  return data; // {job_id, ok}
}

export async function cancelOvernightRun() {
  const { data } = await api.post("/api/overnight_run/cancel");
  return data; // {ok}
}

export async function getOvernightStatus() {
  const { data } = await api.get("/api/overnight_run/status");
  return data;
}

export async function getOvernightLastResult() {
  const { data } = await api.get("/api/overnight_run/last_result");
  return data.result;
}

export async function getOvernightHistory() {
  const { data } = await api.get("/api/overnight_run/history");
  return data.runs;
}

export async function estimateOvernightRun(spec) {
  const { data } = await api.post("/api/overnight_run/estimate", spec);
  return data; // {combos_per_asset, n_assets, total_combos, projected_grid_seconds, refuse, warn}
}

// ---------------------------------------------------------------------------
// Cost Sweep
// ---------------------------------------------------------------------------

export async function startCostSweep(spec) {
  const { data } = await api.post("/api/cost_sweep/start", spec);
  return data; // {job_id, ok}
}

export async function cancelCostSweep() {
  const { data } = await api.post("/api/cost_sweep/cancel");
  return data; // {ok}
}

export async function getCostSweepStatus() {
  const { data } = await api.get("/api/cost_sweep/status");
  return data;
}

export async function getCostSweepLastResult() {
  const { data } = await api.get("/api/cost_sweep/last_result");
  return data.result;
}

// ---------------------------------------------------------------------------
// Monte Carlo
// ---------------------------------------------------------------------------

/** Run a Monte Carlo simulation against 1..N strategies.
 *  `strategies` is `[{strategy_id, symbol, timeframe, params, priority}]`.
 *  method = "trade_bootstrap" | "block_bootstrap" | "synthetic".
 *  N≥2 runs MC over the portfolio aggregate equity/trades. Synthetic
 *  requires all strategies share the same (symbol, timeframe). */
export async function runMonteCarlo({ strategies, start_time, end_time,
                                      method, n_sims, block_size, seed }) {
  const { data } = await api.post("/api/montecarlo/run", {
    strategies, start_time, end_time,
    method, n_sims, block_size, seed,
  });
  return data;
}

// ---------------------------------------------------------------------------
// Market Lab — read-only structural analysis (synchronous)
// ---------------------------------------------------------------------------

/** Regime classification + forward-return / transition stats. */
export async function marketLabRegime({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/regime", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

/** Regime Studio: detector methods + their sliders, answer-key sliders, default split dates. */
export async function marketLabRegimeStudioCatalog() {
  const { data } = await api.get("/api/marketlab/regime-studio/catalog");
  return data;
}

/** Regime Studio run: detector + answer-key segments for the dates on screen, and
 *  tune/check scores. params: { method, knobs, answer, check_start, holdout_start, include_candles }. */
export async function marketLabRegimeStudio({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/regime-studio", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

/** Regime Studio "Trade it": the colors through the normal engine (Tune / Check stats). */
export async function marketLabRegimeStudioTradeIt({ symbol, timeframe, params }) {
  const { data } = await api.post("/api/marketlab/regime-studio/trade-it", { symbol, timeframe, params });
  return data;
}

/** Regime Studio coin-flip test: real coin vs 20 shuffled copies (params.period = tune | check). */
export async function marketLabRegimeStudioCoinFlip({ symbol, timeframe, params }) {
  const { data } = await api.post("/api/marketlab/regime-studio/coin-flip", { symbol, timeframe, params });
  return data;
}

/** Regime Studio live check: regime_trend's live part vs its backtest part with these settings. */
export async function marketLabRegimeStudioLiveCheck({ symbol, timeframe, params }) {
  const { data } = await api.post("/api/marketlab/regime-studio/live-check", { symbol, timeframe, params });
  return data;
}

/** Regime Studio scorecard: one coin + timeframe cell (quick trades vs 20 shuffles, Tune and Check). */
export async function marketLabRegimeStudioScorecard({ symbol, timeframe, params }) {
  const { data } = await api.post("/api/marketlab/regime-studio/scorecard", { symbol, timeframe, params });
  return data;
}

/** Causal Gaussian-HMM regime classification (same response shape as marketLabRegime).
 *  The HMM re-fits across history, so a cold run can take a while — allow up to 5 min. */
export async function marketLabRegimeHmm({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/regime-hmm", {
    symbol, timeframe, start_time, end_time, params,
  }, { timeout: 300_000 });
  return data;
}

/** Realized vol, clustering, EWMA/persistence forecast + skill. */
export async function marketLabVolatility({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/volatility", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

/** Day/hour (UTC) returns, autocorrelation, distribution, conditional streaks. */
export async function marketLabStatistics({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/statistics", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

export async function marketLabWeekdayWindows({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/weekday-windows", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

export async function marketLabPairCheck({ symbol_y, symbol_x, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/pair-check", {
    symbol_y, symbol_x, timeframe, start_time, end_time, params,
  });
  return data;
}

// Drift Check scans every coin, so it can run for a minute or more.
export async function marketLabDriftCheck({ anchor, timeframe, params }) {
  const { data } = await api.post("/api/marketlab/drift-check", { anchor, timeframe, params }, { timeout: 900_000 });
  return data;
}

export async function marketLabDriftUniverse({ anchor, timeframe }) {
  const { data } = await api.post("/api/marketlab/drift-check/universe", { anchor, timeframe });
  return data;
}

export async function marketLabDriftOpenHoldout({ anchor, timeframe, params, confirm }) {
  const { data } = await api.post("/api/marketlab/drift-check/open-holdout",
    { anchor, timeframe, params, confirm }, { timeout: 900_000 });
  return data;
}

/** Mean-reversion alpha scanner: VWMA z-score + RSI setup edge, by regime, with significance. */
export async function marketLabScan({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/scan", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

/** Black-Scholes fade safety: do low-stretch VWMA-reversion setups carry the edge? */
export async function marketLabFadeSafety({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/fade-safety", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

/** Feature importance: which causal indicators predict the next move (honest train/test). */
export async function marketLabFeatureImportance({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/feature-importance", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

/** Mean-reversion scan across many symbols → ranked edge table. */
export async function marketLabScanBatch({ symbols, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/scan-batch", {
    symbols, timeframe, start_time, end_time, params,
  });
  return data;
}

/** KMeans candle-shape clustering with forward-return stats per cluster. */
export async function marketLabPatterns({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/patterns", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

/** Similarity search: nearest historical windows to the latest window + their outcomes. */
export async function marketLabSimilarity({ symbol, timeframe, start_time, end_time, params }) {
  const { data } = await api.post("/api/marketlab/similarity", {
    symbol, timeframe, start_time, end_time, params,
  });
  return data;
}

// Model Bench (async LSTM training job)
export async function startModelBench(spec) {
  const { data } = await api.post("/api/modelbench/start", spec);
  return data; // {job_id, ok}
}
export async function cancelModelBench() {
  const { data } = await api.post("/api/modelbench/cancel");
  return data;
}
export async function getModelBenchStatus() {
  const { data } = await api.get("/api/modelbench/status");
  return data;
}
export async function getModelBenchLastResult() {
  const { data } = await api.get("/api/modelbench/last_result");
  return data.result;
}

// ---------------------------------------------------------------------------
// AI Insights (Claude-powered, backend-proxied)
// ---------------------------------------------------------------------------

export async function aiAnalyzeMonteCarlo(mc_result) {
  // AI calls can take ~30s with adaptive thinking, override default timeout.
  const { data } = await api.post("/api/ai/insights/monte-carlo",
    { mc_result }, { timeout: 180_000 });
  return data; // {text, model, usage}
}

export async function aiAnalyzeWalkForward(wf_result) {
  const { data } = await api.post("/api/ai/insights/walkforward",
    { wf_result }, { timeout: 180_000 });
  return data;
}

export async function aiAnalyzeBacktestSection(result, section) {
  const { data } = await api.post("/api/ai/insights/backtest-section",
    { result, section }, { timeout: 180_000 });
  return data; // {text, model, usage}
}

export async function aiAnalyzeWalkForwardSection(result, section) {
  const { data } = await api.post("/api/ai/insights/walkforward-section",
    { result, section }, { timeout: 180_000 });
  return data; // {text, model, usage}
}

export async function aiChatWalkForward(messages, wf_result) {
  const { data } = await api.post("/api/ai/chat/walkforward",
    { messages, wf_result }, { timeout: 180_000 });
  return data; // {text, model, usage}
}

export async function aiSuggestWalkForward(meta) {
  const { data } = await api.post("/api/ai/suggest/walkforward",
    meta, { timeout: 180_000 });
  return data; // {suggestion: {is_bars, oos_bars, n_trials, metric, rationale, expected_windows}, ...}
}

// ---------------------------------------------------------------------------
// AI Strategy Builder (SSE streaming, tool-using chat behind the Sandbox)
// ---------------------------------------------------------------------------

/**
 * Stream one strategy-builder turn. POSTs the conversation + context and reads
 * the text/event-stream response, dispatching parsed events to `handlers`:
 *   onToken({text})            streaming assistant text
 *   onProposal({tool_use_id, name, input})  mutating tool awaiting approval
 *   onBacktest({result})       full backtest payload for the chart
 *   onToolRan({name, summary}) a safe tool finished
 *   onStrategiesChanged()      a file changed — refresh strategy lists
 *   onState({messages})        updated opaque message array to persist + resend
 *   onDone({awaiting_approval?})  turn finished
 *   onError({message})
 *   onClose()                  stream closed (always fires last)
 * Returns an AbortController so the caller can cancel.
 */
export function streamStrategyBuilder(payload, handlers = {}) {
  return _streamSse("/api/strategy-builder/chat", payload, handlers);
}

/**
 * Stream one Regime Studio coach turn (Market Lab, Part 4). Same events as the
 * strategy builder: onToken, onToolRan({name, summary, tried}), onProposal({method,
 * knobs, reason}), onState, onDone, onError, onClose. Returns an AbortController.
 */
export function streamRegimeCoach(payload, handlers = {}) {
  return _streamSse("/api/marketlab/regime-studio/coach", payload, handlers);
}

function _streamSse(path, payload, handlers) {
  const controller = new AbortController();
  (async () => {
    try {
      const res = await fetch(`${baseURL}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
      if (!res.ok || !res.body) {
        let msg = `HTTP ${res.status}`;
        try { const j = await res.json(); msg = j.error || msg; } catch { /* ignore */ }
        handlers.onError?.({ message: msg });
        return;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {   // SSE frames split on blank line
          const frame = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          _dispatchSse(frame, handlers);
        }
      }
    } catch (e) {
      if (e.name !== "AbortError") handlers.onError?.({ message: e.message });
    } finally {
      handlers.onClose?.();
    }
  })();
  return controller;
}

function _dispatchSse(frame, handlers) {
  let event = "message";
  const dataLines = [];
  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
  }
  if (!dataLines.length) return;
  let data;
  try { data = JSON.parse(dataLines.join("\n")); } catch { return; }
  ({
    token: handlers.onToken,
    proposal: handlers.onProposal,
    backtest_result: handlers.onBacktest,
    tool_ran: handlers.onToolRan,
    strategies_changed: handlers.onStrategiesChanged,
    state: handlers.onState,
    done: handlers.onDone,
    error: handlers.onError,
  })[event]?.(data);
}

// ---------------------------------------------------------------------------
// Live Alerts (webhook dispatcher for live strategy signals)
// ---------------------------------------------------------------------------

export async function getLiveAlerts() {
  const { data } = await api.get("/api/live-alerts");
  return data.rules; // [{strategy_id, symbol, enabled, webhook_url, secret, strategy_alias, leverage}]
}

export async function saveLiveAlerts(rules) {
  const { data } = await api.put("/api/live-alerts", { rules });
  return data.rules;
}

// dry_run defaults to TRUE (builds + logs the payload, never POSTs). Pass
// dry_run: false explicitly for a real send.
export async function testLiveAlert({ rule_name, action = "BUY", dry_run = true }) {
  const { data } = await api.post("/api/live-alerts/test", { rule_name, action, dry_run });
  return data; // {ok, url?, payload?: {secret redacted}, error?}
}

// Server-side strategy presets (persisted to data/presets.json, git-trackable).
export async function getPresets(strategyId) {
  const { data } = await api.get("/api/presets", { params: { strategy_id: strategyId } });
  return data.presets; // {name: params}
}

// Same call, but keeps the provenance map ({name: {symbol, timeframe, source,
// created, oos_return_pct}}) that says where each preset came from.
export async function getPresetsFull(strategyId) {
  const { data } = await api.get("/api/presets", { params: { strategy_id: strategyId } });
  return { presets: data.presets || {}, meta: data.meta || {} };
}

// `meta` is optional: omit it and the server PRESERVES the stored provenance for
// every preset name that survives the replace (so a params-only save can't wipe it).
export async function savePresets(strategyId, presets, meta) {
  const body = { strategy_id: strategyId, presets };
  if (meta) body.meta = meta;
  const { data } = await api.put("/api/presets", body);
  return data.presets; // {name: params}
}

// Skills catalog + Quant Researcher (AI-generated theories in docs/research).
export async function getSkills() {
  const { data } = await api.get("/api/skills");
  return data.skills; // [{id, name, icon, category, kind, summary}]
}

export async function runSkill(skill_id, params) {
  // Generator skills can take 10-30s — give the call generous headroom.
  const { data } = await api.post("/api/skills/run", { skill_id, params }, { timeout: 180_000 });
  return data; // {name, title, markdown, spec, model, usage}
}

export async function listResearch() {
  const { data } = await api.get("/api/skills/research");
  return data.items; // [{name, title, created, size}]
}

export async function getResearch(name) {
  const { data } = await api.get(`/api/skills/research/${encodeURIComponent(name)}`);
  return data; // {name, markdown}
}

// Report Import — parse an uploaded TradeStation Performance Report CSV.
// One-off, session-only: no persistence on the server. Returns the full
// dashboard payload {meta, reported, recomputed, equity_curve, ...}.
export async function parseTradestationReport(file) {
  const form = new FormData();
  form.append("file", file);
  const { data } = await api.post("/api/report/tradestation", form, {
    headers: { "Content-Type": "multipart/form-data" },
    timeout: 120_000,
  });
  return data;
}
