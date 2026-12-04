import { useEffect, useMemo, useRef, useState } from "react";
import SymbolSelector from "../SymbolSelector.jsx";
import TimeframeSelector from "../TimeframeSelector.jsx";
import DateRangePicker from "../DateRangePicker.jsx";
import { usePersistentState } from "../../services/usePersistentState.js";
import {
  marketLabRegimeStudio, marketLabRegimeStudioCatalog, marketLabRegimeStudioTradeIt,
  marketLabRegimeStudioCoinFlip, marketLabRegimeStudioLiveCheck,
} from "../../services/api.js";
import { fmtNum, fmtInt, fmtPct, fmtDateLong, fmtDateStr } from "../../services/format.js";
import RegimeStudioChart, { STUDIO_COLORS, STUDIO_LABELS } from "./RegimeStudioChart.jsx";
import RegimeStudioScorecard, { luckPct } from "./RegimeStudioScorecard.jsx";
import RegimeStudioCoach from "./RegimeStudioCoach.jsx";

/**
 * Regime Studio (Market Lab) — color candles Up / Down / Sideways with a causal
 * detector, compare against a hindsight answer key, and score it honestly on a
 * Tune | Check | Holdout date split. The check period stays hidden until you
 * reveal it (any slider change hides it again); the holdout is never shown.
 * Backend: services/regime_studio.py + services/strategies/trend_regimes.py.
 */
const DAY = 86400;
const COLORS = ["up", "side", "down"];

function isoToEpoch(s, endOfDay = false) {
  if (!s) return undefined;
  const [y, m, d] = s.split("-").map(Number);
  return Math.floor(Date.UTC(y, m - 1, d, endOfDay ? 23 : 0, endOfDay ? 59 : 0, endOfDay ? 59 : 0) / 1000);
}
const epochToIso = (e) => new Date(e * 1000).toISOString().slice(0, 10);
const pts = (v) => (v == null ? "—" : `${v >= 0 ? "+" : ""}${fmtNum(v)} pts`);

function knobValues(specs, saved) {
  const out = {};
  for (const k of specs || []) out[k.key] = saved?.[k.key] ?? k.default;
  return out;
}

export default function RegimeStudioTab({
  symbol, setSymbol, timeframe, setTimeframe, symbols, datasets, tfsForSymbol, currentDataset,
}) {
  const [catalog, setCatalog] = useState(null);
  const [method, setMethod] = usePersistentState("ql.mlab.studio.method", "ma_slope");
  const [knobsBy, setKnobsBy] = usePersistentState("ql.mlab.studio.knobs", {});
  const [answerSaved, setAnswerSaved] = usePersistentState("ql.mlab.studio.answer", {});
  const [split, setSplit] = usePersistentState("ql.mlab.studio.split", { check: "2024-11-06", holdout: "2025-11-06" });
  const [view, setView] = usePersistentState("ql.mlab.studio.view", { start: "", end: "" });
  const [show, setShow] = usePersistentState("ql.mlab.studio.show", { up: true, side: true, down: true });
  const [mode, setMode] = usePersistentState("ql.mlab.studio.mode", "background");
  const [reveals, setReveals] = usePersistentState("ql.mlab.studio.reveals", {});
  const [revealedFor, setRevealedFor] = useState(null);
  const [coachOpen, setCoachOpen] = usePersistentState("ql.mlab.studio.coach", false);
  const [fwd, setFwd] = usePersistentState("ql.mlab.studio.fwd", 24);
  const [markerSide, setMarkerSide] = usePersistentState("ql.mlab.studio.markers", "both");
  // Part 2 results, each stamped with the settings it was run on (stale = different now)
  const [tradeRes, setTradeRes] = useState(null);   // {sig, data}
  const [flipRes, setFlipRes] = useState({});       // period -> {sig, data}
  const [liveRes, setLiveRes] = useState(null);     // {sig, data}
  const [busy, setBusy] = useState({});             // trade | tune | check | live -> bool
  const [p2Error, setP2Error] = useState(null);

  const [res, setRes] = useState(null);
  const [candles, setCandles] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const reqId = useRef(0);
  const loadedKey = useRef(null);

  useEffect(() => {
    marketLabRegimeStudioCatalog().then(setCatalog).catch((e) => setError(e?.message || "catalog failed"));
  }, []);

  const spec = catalog?.methods?.[method];
  const knobs = useMemo(() => knobValues(spec?.knobs, knobsBy[method]), [spec, knobsBy, method]);
  const answer = useMemo(() => knobValues(catalog?.answer_knobs, answerSaved), [catalog, answerSaved]);
  const setKnob = (k, v) => setKnobsBy({ ...knobsBy, [method]: { ...knobs, [k]: v } });
  const setAnswer = (k, v) => setAnswerSaved({ ...answer, [k]: v });

  // The studio always uses the saved file with the most candles (e.g. the 1h built
  // from 15m since 2017, not a 2-year 1h download). The backend picks the same one.
  const ds = useMemo(() => {
    const rows = (datasets || []).filter((d) => d.symbol === symbol && d.timeframe === timeframe);
    rows.sort((a, b) => (b.rows || 0) - (a.rows || 0) || (b.last_time || 0) - (a.last_time || 0));
    return rows[0] || currentDataset;
  }, [datasets, symbol, timeframe, currentDataset]);

  // Dates on screen. Default: the last year of the Tune period.
  const firstIso = ds?.first_time ? epochToIso(ds.first_time) : "";
  const lastIso = ds?.last_time ? epochToIso(ds.last_time) : "";
  const defaultView = useMemo(() => {
    const ce = isoToEpoch(split.check);
    let start = epochToIso(ce - 365 * DAY);
    if (firstIso && start < firstIso) start = firstIso;
    return { start, end: epochToIso(ce - DAY) };
  }, [split.check, firstIso]);
  const viewRange = view.start && view.end ? view : defaultView;
  const presets = [
    { label: "Last year of Tune", range: { start: "", end: "" } },
    { label: "All of Tune", range: { start: firstIso, end: epochToIso(isoToEpoch(split.check) - DAY) } },
    { label: "Check", range: { start: split.check, end: epochToIso(isoToEpoch(split.holdout) - DAY) } },
  ];

  const settingsSig = JSON.stringify({ symbol, timeframe, method, knobs, answer, split });
  const checkRevealed = revealedFor === settingsSig;
  const revealKey = `${symbol}|${timeframe}`;
  const revealCount = reveals[revealKey] || 0;

  // ---- fetch (debounced; newest request wins; candles only when the view changes) ----
  useEffect(() => {
    if (!catalog || !symbol || !ds || !spec) return;
    const id = ++reqId.current;
    const candleKey = `${symbol}|${timeframe}|${viewRange.start}|${viewRange.end}`;
    const t = setTimeout(async () => {
      setLoading(true);
      setError(null);
      try {
        const data = await marketLabRegimeStudio({
          symbol, timeframe,
          start_time: isoToEpoch(viewRange.start),
          end_time: isoToEpoch(viewRange.end, true),
          params: {
            method, knobs, answer,
            check_start: isoToEpoch(split.check),
            holdout_start: isoToEpoch(split.holdout),
            include_candles: loadedKey.current !== candleKey,
            fwd,
          },
        });
        if (id !== reqId.current) return;
        if (data.candles) {
          setCandles(data.candles);
          loadedKey.current = candleKey;
        }
        setRes(data);
      } catch (e) {
        if (id === reqId.current) setError(e?.response?.data?.error || e.message);
      } finally {
        if (id === reqId.current) setLoading(false);
      }
    }, 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [catalog, symbol, timeframe, ds, method, settingsSig, viewRange.start, viewRange.end, fwd]);

  const meta = res?.meta;
  const masks = useMemo(() => {
    if (!meta) return [];
    const m = [];
    if (!checkRevealed && meta.check_from != null) {
      m.push({ from: meta.check_from, to: meta.holdout_from, kind: "check",
               label: "Check — hidden until revealed" });
    }
    if (meta.holdout_from != null) {
      m.push({ from: meta.holdout_from, to: null, kind: "holdout",
               label: "Holdout — locked" });
    }
    return m;
  }, [meta, checkRevealed]);

  function revealCheck() {
    setRevealedFor(settingsSig);
    setReveals({ ...reveals, [revealKey]: revealCount + 1 });
  }

  // ---- Part 2: Trade it / coin-flip / live check (run on a button, not on every slider move) ----
  const tradeSig = JSON.stringify({ symbol, timeframe, method, knobs, split });
  const liveSig = JSON.stringify({ symbol, timeframe, method, knobs });
  const tradeFresh = tradeRes?.sig === tradeSig;
  const p2Params = () => ({
    method, knobs, answer,
    check_start: isoToEpoch(split.check), holdout_start: isoToEpoch(split.holdout),
  });
  async function runP2(key, call, done) {
    setBusy((b) => ({ ...b, [key]: true }));
    setP2Error(null);
    try {
      done(await call());
    } catch (e) {
      setP2Error(e?.response?.data?.error || e.message);
    } finally {
      setBusy((b) => ({ ...b, [key]: false }));
    }
  }
  const runTrade = () => {
    const sig = tradeSig;
    runP2("trade", () => marketLabRegimeStudioTradeIt({ symbol, timeframe, params: p2Params() }),
          (data) => setTradeRes({ sig, data }));
  };
  const runFlip = (period) => {
    const sig = settingsSig;
    runP2(period, () => marketLabRegimeStudioCoinFlip({ symbol, timeframe, params: { ...p2Params(), period } }),
          (data) => setFlipRes((r) => ({ ...r, [period]: { sig, data } })));
  };
  const runLive = () => {
    const sig = liveSig;
    runP2("live", () => marketLabRegimeStudioLiveCheck({ symbol, timeframe, params: p2Params() }),
          (data) => setLiveRes({ sig, data }));
  };

  // Buy / sell arrows for the trades on screen. Check-period trades stay hidden until
  // the check is revealed; nothing reaches the holdout (the run stops before it).
  const markers = useMemo(() => {
    const trades = tradeFresh ? tradeRes.data.trades : null;
    if (!trades || !candles?.time?.length || markerSide === "off") return [];
    const t0 = candles.time[0];
    const t1 = candles.time[candles.time.length - 1];
    const hideFrom = checkRevealed ? isoToEpoch(split.holdout) : isoToEpoch(split.check);
    const visible = (t) => t >= t0 && t <= t1 && t < hideFrom;
    const out = [];
    for (const [et, xt, s] of trades) {
      if ((markerSide === "long" && s !== 1) || (markerSide === "short" && s !== -1)) continue;
      const long = s === 1;
      if (visible(et)) {
        out.push({ time: et, position: long ? "belowBar" : "aboveBar", shape: long ? "arrowUp" : "arrowDown",
                   color: long ? STUDIO_COLORS.up : STUDIO_COLORS.down });
      }
      if (visible(xt)) {
        out.push({ time: xt, position: long ? "aboveBar" : "belowBar", shape: "circle", color: "#e2e8f0" });
      }
    }
    return out.sort((a, b) => a.time - b.time);
  }, [tradeFresh, tradeRes, candles, markerSide, checkRevealed, split.check, split.holdout]);

  return (
    <div className={coachOpen ? "grid xl:grid-cols-[minmax(0,1fr)_400px] gap-4 items-start" : ""}>
    <div className="space-y-4 min-w-0">
      {/* ---- setup bar ---- */}
      <section className="rounded-xl border border-line bg-bg-panel/60 p-4 space-y-2">
        <div className="flex flex-wrap items-end gap-4">
          <SymbolSelector value={symbol} options={symbols} datasets={datasets} onChange={setSymbol} />
          <TimeframeSelector value={timeframe} onChange={setTimeframe} available={tfsForSymbol} />
          <DateRangePicker start={viewRange.start} end={viewRange.end} min={firstIso} max={lastIso}
                           onChange={(r) => setView(r)} />
          <div className="flex gap-1">
            {presets.map((p) => (
              <button key={p.label} onClick={() => setView(p.range)}
                className="px-2.5 py-1 text-xs rounded-md border border-line text-muted hover:text-text hover:border-accent-blue">
                {p.label}
              </button>
            ))}
          </div>
          <span className="text-xs text-muted ml-auto">{loading ? "updating…" : ""}</span>
          <button onClick={() => setCoachOpen(!coachOpen)}
            className={`px-3 py-1.5 text-xs rounded-md border ${coachOpen
              ? "border-accent-blue bg-accent-blue/20 text-text" : "border-line text-muted hover:text-text hover:border-accent-blue"}`}>
            {coachOpen ? "Hide AI coach" : "AI coach"}
          </button>
        </div>
        <p className="text-[11px] text-muted">
          How to use it: <b className="text-text">1.</b> Shape the <b className="text-text">answer key</b> by eye until
          its strip matches what you'd call a trend (allowed — it only grades). <b className="text-text">2.</b> Move the{" "}
          <b className="text-text">detector</b> sliders to raise "Beats a lazy guess" on Tune while keeping lag and flips low.
          Prefer settings where nearby values score about the same. <b className="text-text">3.</b> Reveal the
          check period once, when you're done.
        </p>
      </section>

      {error && (
        <div className="rounded-md border border-loss/40 bg-loss/10 px-4 py-3 text-sm text-loss">{error}</div>
      )}

      <div className="grid lg:grid-cols-[1fr_330px] gap-4 items-start">
        {/* ---- chart ---- */}
        <section className="rounded-xl border border-line bg-bg-panel/60 p-4 space-y-2 min-w-0">
          <div className="flex flex-wrap items-center gap-3">
            {COLORS.map((c) => (
              <label key={c} className="flex items-center gap-1.5 text-xs cursor-pointer select-none">
                <input type="checkbox" checked={!!show[c]} onChange={() => setShow({ ...show, [c]: !show[c] })} />
                <span className="w-3 h-3 rounded-sm" style={{ background: STUDIO_COLORS[c] }} />
                {STUDIO_LABELS[c]}
              </label>
            ))}
            <div className="flex rounded-md border border-line overflow-hidden ml-2 text-xs">
              {[["background", "Color background"], ["candles", "Color candles"]].map(([v, l]) => (
                <button key={v} onClick={() => setMode(v)}
                  className={`px-2.5 py-1 ${mode === v ? "bg-accent-blue/20 text-text" : "text-muted hover:text-text"}`}>
                  {l}
                </button>
              ))}
            </div>
            {meta && (
              <span className="text-[11px] text-muted ml-auto">
                {fmtInt(meta.view.bars)} candles · {fmtDateLong(meta.view.start_time)} – {fmtDateLong(meta.view.end_time)}
                {meta.broker ? ` · file: ${meta.broker}` : ""}
              </span>
            )}
          </div>
          {tradeFresh && (
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
              <span>Trade arrows:</span>
              <div className="flex rounded-md border border-line overflow-hidden">
                {[["both", "Both"], ["long", "Longs"], ["short", "Shorts"], ["off", "Off"]].map(([v, l]) => (
                  <button key={v} onClick={() => setMarkerSide(v)}
                    className={`px-2 py-0.5 ${markerSide === v ? "bg-accent-blue/20 text-text" : "hover:text-text"}`}>
                    {l}
                  </button>
                ))}
              </div>
              <span>
                <span style={{ color: STUDIO_COLORS.up }}>▲</span> buy ·{" "}
                <span style={{ color: STUDIO_COLORS.down }}>▼</span> sell short ·{" "}
                <span className="text-text">●</span> close. Placed on the candle the order fills (the open
                after the color changed).
              </span>
            </div>
          )}
          {meta?.view?.capped && (
            <div className="text-[11px] text-amber-400">
              Showing the last {fmtInt(meta.view.bars)} candles of your range. Pick a shorter range to see the rest.
            </div>
          )}
          {candles ? (
            <RegimeStudioChart candles={candles} detector={res?.detector} answer={res?.answer}
                               masks={masks} show={show} mode={mode} height={460} markers={markers} />
          ) : (
            <div className="h-[460px] flex items-center justify-center text-sm text-muted">
              {loading ? "Loading candles…" : "Pick a coin and timeframe."}
            </div>
          )}
        </section>

        {/* ---- controls ---- */}
        <section className="rounded-xl border border-line bg-bg-panel/60 p-4 space-y-4">
          <div>
            <div className="text-[10px] uppercase tracking-wider text-muted mb-1">Detector (what you'd know live)</div>
            <select value={method} onChange={(e) => setMethod(e.target.value)}
              className="w-full px-2 py-1.5 text-sm rounded-md bg-bg-panel border border-line focus:outline-none focus:border-accent-blue">
              {Object.entries(catalog?.methods || {}).map(([id, m]) => (
                <option key={id} value={id}>{m.label}</option>
              ))}
            </select>
            {spec && <p className="text-[11px] text-muted mt-1.5">{spec.summary}</p>}
          </div>
          <div className="space-y-3">
            {(spec?.knobs || []).map((k) => (
              <Slider key={k.key} spec={k} value={knobs[k.key]} onChange={(v) => setKnob(k.key, v)} />
            ))}
            {spec && (
              <button onClick={() => setKnobsBy({ ...knobsBy, [method]: {} })}
                className="text-[11px] text-muted hover:text-text underline underline-offset-2">
                reset detector to defaults
              </button>
            )}
          </div>

          <div className="border-t border-line pt-3 space-y-3">
            <div>
              <div className="text-[10px] uppercase tracking-wider text-muted">Answer key (hindsight)</div>
              <p className="text-[11px] text-muted mt-1">
                The "true" trend, drawn from swings with the future known. It only grades the
                detector and never trades, so tuning it by eye is fine. Sizes are in typical candle
                moves of this coin.
              </p>
            </div>
            {(catalog?.answer_knobs || []).map((k) => (
              <Slider key={k.key} spec={k} value={answer[k.key]} onChange={(v) => setAnswer(k.key, v)} />
            ))}
          </div>

          <div className="border-t border-line pt-3 space-y-2">
            <div className="text-[10px] uppercase tracking-wider text-muted">Date split</div>
            <SplitDate label="Check starts" value={split.check} max={split.holdout}
                       onChange={(v) => setSplit({ ...split, check: v })} />
            <SplitDate label="Holdout starts" value={split.holdout} min={split.check}
                       onChange={(v) => setSplit({ ...split, holdout: v })} />
            <p className="text-[11px] text-muted">
              Tune: before {fmtDateStr(split.check)}. Check: {fmtDateStr(split.check)} – {fmtDateStr(split.holdout)}.
              Holdout: from {fmtDateStr(split.holdout)}, locked.
            </p>
          </div>
        </section>
      </div>

      {/* ---- scores ---- */}
      {res && (
        <div className="grid md:grid-cols-2 gap-4">
          <ScorePanel title="Tune" sub="adjust freely" s={res.scores.tune} />
          {checkRevealed ? (
            <ScorePanel title="Check" sub={`revealed · looked ${fmtInt(revealCount)} time${revealCount === 1 ? "" : "s"}`}
                        s={res.scores.check} verdict={verdict(res.scores.tune, res.scores.check)} />
          ) : (
            <section className="rounded-xl border border-line bg-bg-panel/60 p-5 space-y-3">
              <div className="text-sm font-semibold">Check <span className="text-muted font-normal">· hidden</span></div>
              <p className="text-sm text-muted">
                The check period is data your tuning hasn't seen. Look at it once, when you're happy
                with the settings. Every look turns it a little more into tuning data, and changing a
                slider hides it again.
              </p>
              <p className="text-xs text-muted">
                Looked {fmtInt(revealCount)} time{revealCount === 1 ? "" : "s"} for {symbol} {timeframe}.
              </p>
              <button onClick={revealCheck} disabled={!res.scores.check}
                className="px-4 py-1.5 rounded-md bg-accent-grad text-white text-sm font-medium disabled:opacity-40">
                Reveal check
              </button>
            </section>
          )}
        </div>
      )}

      {/* ---- Part 2: does it predict / trade it / coin flip ---- */}
      {res && (
        <PredictPanel predict={res.predict} checkRevealed={checkRevealed} fwd={fwd} setFwd={setFwd}
                      barSec={meta?.bar_seconds} />
      )}

      {p2Error && (
        <div className="rounded-md border border-loss/40 bg-loss/10 px-4 py-3 text-sm text-loss">{p2Error}</div>
      )}

      {res && (
        <TradePanel result={tradeRes} fresh={tradeFresh} busy={!!busy.trade} onRun={runTrade}
                    checkRevealed={checkRevealed} live={liveRes} liveFresh={liveRes?.sig === liveSig}
                    liveBusy={!!busy.live} onLive={runLive} />
      )}

      {res && (
        <FlipPanel results={flipRes} sig={settingsSig} busy={busy} onRun={runFlip} checkRevealed={checkRevealed} />
      )}

      {catalog && (
        <RegimeStudioScorecard symbols={symbols} datasets={datasets} method={method} knobs={knobs} split={split}
          onOpen={(c, tf) => { setSymbol(c); setTimeframe(tf); window.scrollTo({ top: 0, behavior: "smooth" }); }} />
      )}
    </div>

    {coachOpen && (
      <div className="xl:sticky xl:top-4 h-[calc(100vh-2rem)] min-h-[520px]">
        <RegimeStudioCoach catalog={catalog} onClose={() => setCoachOpen(false)}
          context={{ symbol, timeframe, method, knobs, answer, check_start: isoToEpoch(split.check) }}
          onApply={(m, k) => { setMethod(m); setKnobsBy({ ...knobsBy, [m]: k }); }} />
      </div>
    )}
    </div>
  );
}

// --------------------------------------------------------------------------- //
// Part 2 panels
// --------------------------------------------------------------------------- //
const pctOrDash = (v, signed = true) => (v == null ? "—" : fmtPct(v, signed));
const signCls = (v) => (v == null ? "text-muted" : v > 0 ? "text-profit" : v < 0 ? "text-loss" : "text-text");

function humanSpan(sec) {
  if (!sec) return "";
  if (sec < 3600) return `${fmtNum(sec / 60)} minutes`;
  if (sec < 2 * 86400) return `${fmtNum(sec / 3600)} hours`;
  return `${fmtNum(sec / 86400)} days`;
}

function Panel({ title, sub, right, children }) {
  return (
    <section className="rounded-xl border border-line bg-bg-panel/60 p-5 space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="text-sm font-semibold">{title} {sub && <span className="text-muted font-normal">· {sub}</span>}</div>
        {right}
      </div>
      {children}
    </section>
  );
}

function PredictPanel({ predict, checkRevealed, fwd, setFwd, barSec }) {
  const [draft, setDraft] = useState(String(fwd));
  useEffect(() => setDraft(String(fwd)), [fwd]);
  const commit = () => {
    const v = Math.round(Number(draft));
    if (Number.isFinite(v) && v >= 1 && v <= 500) setFwd(v);
    else setDraft(String(fwd));
  };
  const blocks = [["Tune", predict?.tune]];
  if (checkRevealed) blocks.push(["Check", predict?.check]);
  return (
    <Panel title="Does it predict?" sub="what happened after each color"
      right={
        <label className="flex items-center gap-2 text-xs text-muted">
          Look ahead
          <input value={draft} onChange={(e) => setDraft(e.target.value)} onBlur={commit}
            onKeyDown={(e) => e.key === "Enter" && commit()}
            className="w-14 px-2 py-0.5 text-xs font-mono rounded-md bg-bg-panel border border-line focus:outline-none focus:border-accent-blue" />
          candles{barSec ? ` (≈ ${humanSpan(fwd * barSec)})` : ""}
        </label>
      }>
      <p className="text-[11px] text-muted">
        The colors above <i>describe</i> the past. This asks the harder question: after the detector says Up, does
        the price actually keep rising more than usual? "Gap" = the average move after that color minus the average
        move after any candle. If the gap is smaller than its normal wobble (2 standard errors, counting only
        non-overlapping stretches), it's marked <b className="text-text">noise</b>.
      </p>
      <div className={`grid gap-4 ${blocks.length > 1 ? "md:grid-cols-2" : ""}`}>
        {blocks.map(([name, p]) => (
          <div key={name} className="space-y-1.5">
            <div className="text-[10px] uppercase tracking-wider text-muted">{name}</div>
            {!p || p.too_few ? (
              <p className="text-xs text-muted">Too few candles to test.</p>
            ) : (
              <>
                <div className="text-xs text-muted">
                  After any candle: {pctOrDash(p.all.avg_pct)} on average, up {fmtPct(p.all.up_share_pct, false)} of
                  the time · {fmtInt(p.all.n)} candles
                </div>
                {COLORS.map((c) => {
                  const r = p[c];
                  if (!r) return null;
                  if (r.avg_pct == null) {
                    return (
                      <div key={c} className="text-xs text-muted">
                        <span className="font-medium" style={{ color: STUDIO_COLORS[c] }}>{STUDIO_LABELS[c]}</span>: said
                        too rarely to test ({fmtInt(r.n)} candles).
                      </div>
                    );
                  }
                  return (
                    <div key={c} className="flex flex-wrap items-center gap-x-2 text-xs">
                      <span className="w-20 font-medium" style={{ color: STUDIO_COLORS[c] }}>{STUDIO_LABELS[c]}</span>
                      <span>avg {pctOrDash(r.avg_pct)}</span>
                      <span className={r.noise ? "text-muted" : signCls(r.edge_pct)}>gap {pctOrDash(r.edge_pct)}</span>
                      <span className="text-muted">± {fmtNum(2 * r.se_pct)}%</span>
                      <span className={`px-1.5 rounded text-[10px] ${r.noise ? "bg-bg-elev text-muted" : "bg-accent-blue/20 text-text"}`}>
                        {r.noise ? "noise" : "real gap"}
                      </span>
                      <span className="text-muted">· up {fmtPct(r.up_share_pct, false)} · {fmtInt(r.n)} candles</span>
                    </div>
                  );
                })}
              </>
            )}
          </div>
        ))}
      </div>
      <p className="text-[11px] text-muted">
        For a trend detector you'd want Up followed by a positive gap and Down by a negative one. Sideways should
        sit near zero. All "noise" is common: knowing a trend is on doesn't mean it carries on.
      </p>
    </Panel>
  );
}

const VARIANT_LABELS = { both: "Both sides", long: "Longs only", short: "Shorts only" };

function TradeTable({ period }) {
  const rows = [
    ["Trades", (s) => fmtInt(s.n), null],
    ["Win rate", (s) => (s.n ? fmtPct(s.win_rate, false) : "—"), null],
    ["Avg trade", (s) => pctOrDash(s.avg_pct), (s) => s.avg_pct],
    ["Sum of trades", (s) => pctOrDash(s.sum_pct), (s) => s.sum_pct],
    ["All-in growth", (s) => pctOrDash(s.all_in_growth_pct), (s) => s.all_in_growth_pct],
    ["Profit factor", (s) => (s.profit_factor == null ? "—" : fmtNum(s.profit_factor)), null],
    ["Worst dip", (s) => (s.worst_dip_pct == null ? "—" : `-${fmtNum(s.worst_dip_pct)}%`), null],
    ["Avg hold", (s) => (s.avg_hold_hours == null ? "—" : `${fmtNum(s.avg_hold_hours)} h`), null],
  ];
  return (
    <table className="w-full text-xs">
      <thead>
        <tr className="text-[10px] uppercase tracking-wider text-muted">
          <th className="text-left font-normal py-1"></th>
          {Object.values(VARIANT_LABELS).map((l) => <th key={l} className="text-right font-normal py-1">{l}</th>)}
          <th className="text-right font-normal py-1">Hold the coin</th>
        </tr>
      </thead>
      <tbody className="font-mono">
        {rows.map(([label, fmt, val]) => (
          <tr key={label} className="border-t border-line/50">
            <td className="py-1 font-sans text-muted">{label}</td>
            {Object.keys(VARIANT_LABELS).map((v) => {
              const s = period[v] || { n: 0 };
              return (
                <td key={v} className={`py-1 text-right ${val && s.n ? signCls(val(s)) : ""}`}>
                  {s.n || label === "Trades" ? fmt(s) : "—"}
                </td>
              );
            })}
            <td className={`py-1 text-right ${label === "All-in growth" ? signCls(period.hold_pct) : "text-muted"}`}>
              {label === "All-in growth" ? pctOrDash(period.hold_pct) : "—"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function TradePanel({ result, fresh, busy, onRun, checkRevealed, live, liveFresh, liveBusy, onLive }) {
  const d = result?.data;
  const periods = d ? [["Tune", d.periods.tune]] : [];
  if (d && checkRevealed && fresh) periods.push(["Check", d.periods.check]);
  return (
    <Panel title="Trade it" sub="long while Up · short while Down · out while Sideways"
      right={
        <div className="flex items-center gap-2">
          <button onClick={onLive} disabled={liveBusy}
            className="px-3 py-1 text-xs rounded-md border border-line text-muted hover:text-text hover:border-accent-blue disabled:opacity-40">
            {liveBusy ? "Checking…" : "Live check"}
          </button>
          <button onClick={onRun} disabled={busy}
            className="px-4 py-1.5 rounded-md bg-accent-grad text-white text-sm font-medium disabled:opacity-40">
            {busy ? "Running…" : d && fresh ? "Run again" : "Run Trade it"}
          </button>
        </div>
      }>
      <p className="text-[11px] text-muted">
        Turns the detector's colors into trades through the normal backtest engine (strategy "Regime Trend
        (Studio)"): the order fills at the next candle's open, one position at a time, and the run stops before the
        holdout. <b className="text-text">Sum of trades</b> adds each trade's % move. <b className="text-text">All-in
        growth</b> compounds them as if every trade used the whole account, after fees. That is the same unit as
        holding the coin, so compare those two.
      </p>
      {live && (
        <LiveCheckLine data={live.data} fresh={liveFresh} />
      )}
      {!d && !busy && <p className="text-sm text-muted">Press "Run Trade it" when you want to see the trades for these settings.</p>}
      {d && !fresh && (
        <div className="text-xs rounded-md border border-amber-400/40 bg-amber-400/10 text-amber-400 px-3 py-2">
          The settings changed since this run, so these numbers and the chart arrows are out of date. Run it again.
        </div>
      )}
      {d && (
        <div className={`space-y-4 ${fresh ? "" : "opacity-50"}`}>
          {periods.map(([name, p]) => (
            <div key={name} className="space-y-1">
              <div className="text-[11px] text-muted">
                <span className="uppercase tracking-wider text-[10px]">{name}</span>
                {p.start_time != null && <> · {fmtDateLong(p.start_time)} – {fmtDateLong(p.end_time)}</>}
                {" "}· trades counted in the period they opened
              </div>
              <TradeTable period={p} />
            </div>
          ))}
          {fresh && !checkRevealed && (
            <p className="text-xs text-muted">Check-period trades stay hidden until you reveal the check above.</p>
          )}
          <p className="text-[11px] text-muted">
            Costs from Risk Settings: fee {fmtNum(d.costs.fee_pct_side)}% per side, slippage{" "}
            {fmtNum(d.costs.slippage_bps)} bp. Beating "Hold the coin" on Tune proves little on its own: you tuned on
            it. The coin-flip test below asks whether the colors beat luck.
          </p>
        </div>
      )}
    </Panel>
  );
}

function LiveCheckLine({ data, fresh }) {
  const ok = data.live_ready;
  return (
    <div className={`text-xs rounded-md border px-3 py-2 space-y-1 ${fresh ? "" : "opacity-50"} ${
      ok ? "border-profit/40 bg-profit/10" : "border-amber-400/40 bg-amber-400/10"}`}>
      <div>
        <b className={ok ? "text-profit" : "text-amber-400"}>{data.verdict}</b>
        {data.backtest_actions != null && (
          <span className="text-muted">
            {" "}· live part matched {fmtInt(data.matching)} of {fmtInt(data.backtest_actions)} backtest actions on
            the last {fmtInt(data.bars)} candles ({data.from} – {data.to}), with a restart halfway
            {fresh ? "" : " · settings changed since"}
          </span>
        )}
      </div>
      {data.error && <div className="text-loss">{data.error}</div>}
      {(data.differences || []).slice(0, 3).map((x) => (
        <div key={x.time} className="text-muted font-mono">{x.time}: backtest {x.backtest} · live {x.live}</div>
      ))}
      {data.history_note && <div className="text-amber-400">{data.history_note}</div>}
    </div>
  );
}

const FLIP_ROWS = [
  ["trades.both", "Trade sum, both sides", "%"],
  ["trades.long", "Trade sum, longs only", "%"],
  ["trades.short", "Trade sum, shorts only", "%"],
  ["trend_share", "Time in a trend color", "share"],
  ["gain_pts", "Beats a lazy guess", "pts"],
];

function pick(obj, path) {
  return path.split(".").reduce((o, k) => (o == null ? o : o[k]), obj);
}

function flipVerdict(s, money) {
  // With 20 shuffles, a coin with no real trends beats all 20 about 1 time in 21 (≈ 5%),
  // and 19 or more about 2 times in 21 (≈ 10%).
  if (!s) return null;
  if (s.fake_min === s.fake_max && s.real === s.fake_min) return ["muted", "Same as every shuffled coin."];
  const up = luckPct(s.real_beats, s.runs);
  const down = luckPct(s.runs - s.real_beats, s.runs);
  if (up <= 5) return [money ? "profit" : "text", `Higher than all ${fmtInt(s.runs)} shuffled coins (chance by luck ≈ ${fmtNum(up)}%).`];
  if (down <= 5) return [money ? "loss" : "text", `Lower than all ${fmtInt(s.runs)} shuffled coins.`];
  if (up <= 10) return ["warn", `Higher than ${fmtInt(s.real_beats)} of ${fmtInt(s.runs)} (chance by luck ≈ ${fmtNum(up)}%): borderline.`];
  return ["muted", `Inside the shuffled range (higher than ${fmtInt(s.real_beats)} of ${fmtInt(s.runs)})${money ? ": no better than luck." : "."}`];
}

function RangeBar({ s, unit }) {
  // Shuffled copies' min–max as a bar, their median as a tick, the real coin as a dot.
  const lo = Math.min(s.fake_min, s.real);
  const hi = Math.max(s.fake_max, s.real);
  const span = hi - lo || 1;
  const x = (v) => `${(100 * (v - lo)) / span}%`;
  const fmtV = (v) => (unit === "pts" ? pts(v) : unit === "share" ? fmtPct(v, false) : fmtPct(v));
  return (
    <div className="space-y-0.5">
      <div className="relative h-3">
        <div className="absolute top-1 h-1 rounded bg-slate-500/50"
             style={{ left: x(s.fake_min), width: `calc(${x(s.fake_max)} - ${x(s.fake_min)})` }} />
        <div className="absolute top-0 h-3 w-px bg-slate-300" style={{ left: x(s.fake_median) }} />
        <div className="absolute top-0 h-3 w-3 -ml-1.5 rounded-full bg-accent-blue border border-white/70"
             style={{ left: x(s.real) }} />
      </div>
      <div className="flex justify-between text-[10px] text-muted font-mono">
        <span>shuffled {fmtV(s.fake_min)} … {fmtV(s.fake_max)} (median {fmtV(s.fake_median)})</span>
        <span className="text-text">real {fmtV(s.real)}</span>
      </div>
    </div>
  );
}

function FlipResult({ data, stale }) {
  const vcls = { profit: "text-profit", loss: "text-loss", muted: "text-muted", text: "text-text", warn: "text-amber-400" };
  return (
    <div className={`space-y-3 ${stale ? "opacity-50" : ""}`}>
      <div className="text-[11px] text-muted">
        {fmtDateLong(data.start_time)} – {fmtDateLong(data.end_time)} · {fmtInt(data.runs)} shuffled copies · real
        coin's trades: {fmtInt(data.real_trade_counts?.both)} both, {fmtInt(data.real_trade_counts?.long)} long,{" "}
        {fmtInt(data.real_trade_counts?.short)} short
      </div>
      {FLIP_ROWS.map(([path, label, unit]) => {
        const s = pick(data, path);
        if (!s) return null;
        const v = flipVerdict(s, path.startsWith("trades."));
        return (
          <div key={path} className="space-y-1">
            <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
              <span className="font-medium">{label}</span>
              {v && <span className={vcls[v[0]]}>{v[1]}</span>}
            </div>
            <RangeBar s={s} unit={unit} />
          </div>
        );
      })}
    </div>
  );
}

function FlipPanel({ results, sig, busy, onRun, checkRevealed }) {
  const btn = (period, label, disabled) => (
    <button onClick={() => onRun(period)} disabled={disabled || busy[period]}
      className="px-3 py-1 text-xs rounded-md border border-line text-muted hover:text-text hover:border-accent-blue disabled:opacity-40">
      {busy[period] ? "Shuffling…" : label}
    </button>
  );
  const shown = [["tune", "Tune"]];
  if (checkRevealed) shown.push(["check", "Check"]);
  return (
    <Panel title="Coin-flip test" sub="real coin vs the same candles shuffled"
      right={
        <div className="flex gap-2">
          {btn("tune", "Run on Tune")}
          {btn("check", "Run on Check", !checkRevealed)}
        </div>
      }>
      <p className="text-[11px] text-muted">
        Takes the period's candles and puts them in random order 20 times. Every candle's size and the period's
        overall rise or fall stay the same, but real trends are gone. If the strategy earns about as much on the
        shuffled coins, its profit came from the coin's overall drift or from luck, not from spotting trends. The
        blue dot is the real coin; the grey bar is the range of the shuffled ones.
        {!checkRevealed && " The Check run unlocks once you reveal the check."}
      </p>
      <div className={`grid gap-6 ${shown.length > 1 ? "md:grid-cols-2" : ""}`}>
        {shown.map(([period, name]) => {
          const r = results[period];
          return (
            <div key={period} className="space-y-2">
              <div className="text-[10px] uppercase tracking-wider text-muted">{name}</div>
              {r ? (
                <>
                  {r.sig !== sig && (
                    <div className="text-xs text-amber-400">Settings changed since this run. Run it again.</div>
                  )}
                  <FlipResult data={r.data} stale={r.sig !== sig} />
                </>
              ) : (
                <p className="text-xs text-muted">
                  {busy[period] ? "Shuffling and re-running the detector 20 times…" : "Not run yet."}
                </p>
              )}
            </div>
          );
        })}
      </div>
      <p className="text-[11px] text-muted">
        Read the trade rows first. "Beats a lazy guess" often scores as high on shuffled coins: the answer key finds
        "trends" in random data too, so that score alone isn't evidence.
      </p>
    </Panel>
  );
}

// --------------------------------------------------------------------------- //
function verdict(t, c) {
  if (!t || !c || t.too_few || c.too_few) return null;
  if (c.gain_pts <= 0) return ["loss", "On the check period it's no better than a lazy guess."];
  if (t.gain_pts > 0 && c.gain_pts < t.gain_pts / 2) {
    return ["warn", "Much weaker on the check period than on Tune. The settings may be fitted to the tune period."];
  }
  return ["profit", "Holds up on the check period."];
}

function Slider({ spec, value, onChange }) {
  const [help, setHelp] = useState(false);
  const isInt = Number.isInteger(spec.step);
  const fmt = isInt ? fmtInt : fmtNum;
  const clamp = (v) => Math.min(spec.max, Math.max(spec.min, v));
  return (
    <div>
      <div className="flex items-center justify-between text-xs">
        <span className="flex items-center gap-1.5">
          {spec.label}
          <button onClick={() => setHelp(!help)} className="w-4 h-4 rounded-full border border-line text-[9px] text-muted hover:text-text">?</button>
        </span>
        <span className="font-mono text-text">{fmt(value)}</span>
      </div>
      <input type="range" min={spec.min} max={spec.max} step={spec.step} value={value}
        onChange={(e) => onChange(clamp(Number(e.target.value)))}
        className="w-full accent-[#3b82f6]" />
      {help && <p className="text-[11px] text-muted">{spec.help}</p>}
    </div>
  );
}

function SplitDate({ label, value, min, max, onChange }) {
  return (
    <label className="flex items-center justify-between gap-2 text-xs">
      <span className="text-muted">{label}</span>
      <input type="date" value={value} min={min} max={max} onChange={(e) => e.target.value && onChange(e.target.value)}
        className="px-2 py-1 text-xs font-mono rounded-md bg-bg-panel border border-line focus:outline-none focus:border-accent-blue" />
    </label>
  );
}

function ShareBar({ label, share }) {
  return (
    <div className="flex items-center gap-2 text-[11px]">
      <span className="w-20 text-muted">{label}</span>
      <div className="flex-1 flex h-3 rounded overflow-hidden">
        {COLORS.map((c) => (
          <div key={c} title={`${STUDIO_LABELS[c]} ${fmtPct(share?.[c], false)}`}
               style={{ width: `${share?.[c] || 0}%`, background: STUDIO_COLORS[c] }} />
        ))}
      </div>
    </div>
  );
}

function ScorePanel({ title, sub, s, verdict: v }) {
  if (!s) return null;
  const head = (
    <div className="flex items-baseline justify-between gap-2">
      <div className="text-sm font-semibold">{title} <span className="text-muted font-normal">· {sub}</span></div>
      {s.start_time != null && (
        <div className="text-[11px] text-muted">
          {fmtDateLong(s.start_time)} – {fmtDateLong(s.end_time)} · {fmtInt(s.scored_bars ?? s.bars)} candles
        </div>
      )}
    </div>
  );
  if (s.too_few) {
    return (
      <section className="rounded-xl border border-line bg-bg-panel/60 p-5 space-y-2">
        {head}
        <p className="text-sm text-muted">Too few candles in this period to score. This coin's data may start later.</p>
      </section>
    );
  }
  const tr = s.trends?.all || {};
  const vcls = { profit: "text-profit border-profit/40 bg-profit/10", warn: "text-amber-400 border-amber-400/40 bg-amber-400/10",
                 loss: "text-loss border-loss/40 bg-loss/10" };
  return (
    <section className="rounded-xl border border-line bg-bg-panel/60 p-5 space-y-4">
      {head}
      {v && <div className={`text-xs rounded-md border px-3 py-2 ${vcls[v[0]]}`}>{v[1]}</div>}

      <div>
        <div className="text-[10px] uppercase tracking-wider text-muted">Beats a lazy guess by</div>
        <div className={`text-3xl font-mono mt-1 ${s.gain_pts > 0 ? "text-profit" : "text-loss"}`}>{pts(s.gain_pts)}</div>
        <div className="text-xs text-muted mt-1">
          Agrees with the answer key on {fmtPct(s.agreement_pct, false)} of candles. Always saying
          "{STUDIO_LABELS[s.lazy_label]}" would score {fmtPct(s.lazy_pct, false)}.
        </div>
      </div>

      <div className="grid grid-cols-3 gap-3">
        <Mini title="Trends caught" value={fmtPct(tr.caught_pct, false)} sub={`of ${fmtInt(tr.n)} trends`} />
        <Mini title="Median lag" value={`${fmtNum(tr.median_lag_bars)} candles`}
              sub={tr.median_lag_hours != null ? `≈ ${fmtNum(tr.median_lag_hours)} hours late` : ""} />
        <Mini title="Color changes" value={fmtNum(s.flips_per_day)} sub="per day" />
      </div>

      <div className="space-y-1">
        <div className="text-[10px] uppercase tracking-wider text-muted">When the detector says…</div>
        {COLORS.map((c) => {
          const w = s.when_said?.[c];
          if (!w) return null;
          const better = w.right_pct != null && w.base_pct != null && w.right_pct > w.base_pct;
          return (
            <div key={c} className="flex items-center gap-2 text-xs">
              <span className="w-20 font-medium" style={{ color: STUDIO_COLORS[c] }}>{STUDIO_LABELS[c]}</span>
              <span className={better ? "text-text" : "text-muted"}>
                right {fmtPct(w.right_pct, false)}
              </span>
              <span className="text-muted">· {fmtPct(w.base_pct, false)} of candles really are · said {fmtInt(w.n)} times</span>
            </div>
          );
        })}
      </div>

      <div className="space-y-1.5">
        <div className="text-[10px] uppercase tracking-wider text-muted">Time in each color</div>
        <ShareBar label="Answer key" share={s.answer_share} />
        <ShareBar label="Detector" share={s.detector_share} />
      </div>
    </section>
  );
}

function Mini({ title, value, sub }) {
  return (
    <div className="rounded-lg border border-line bg-bg-elev/40 p-3">
      <div className="text-[10px] uppercase tracking-wider text-muted">{title}</div>
      <div className="text-base font-mono mt-0.5">{value}</div>
      {sub && <div className="text-[11px] text-muted">{sub}</div>}
    </div>
  );
}
