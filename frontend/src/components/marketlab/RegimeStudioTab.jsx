import { useEffect, useMemo, useRef, useState } from "react";
import SymbolSelector from "../SymbolSelector.jsx";
import TimeframeSelector from "../TimeframeSelector.jsx";
import DateRangePicker from "../DateRangePicker.jsx";
import { usePersistentState } from "../../services/usePersistentState.js";
import { marketLabRegimeStudio, marketLabRegimeStudioCatalog } from "../../services/api.js";
import { fmtNum, fmtInt, fmtPct, fmtDateLong, fmtDateStr } from "../../services/format.js";
import RegimeStudioChart, { STUDIO_COLORS, STUDIO_LABELS } from "./RegimeStudioChart.jsx";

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

  // Dates on screen. Default: the last year of the Tune period.
  const firstIso = currentDataset?.first_time ? epochToIso(currentDataset.first_time) : "";
  const lastIso = currentDataset?.last_time ? epochToIso(currentDataset.last_time) : "";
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
    if (!catalog || !symbol || !currentDataset || !spec) return;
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
  }, [catalog, symbol, timeframe, currentDataset, method, settingsSig, viewRange.start, viewRange.end]);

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

  return (
    <div className="space-y-4">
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
              </span>
            )}
          </div>
          {meta?.view?.capped && (
            <div className="text-[11px] text-amber-400">
              Showing the last {fmtInt(meta.view.bars)} candles of your range. Pick a shorter range to see the rest.
            </div>
          )}
          {candles ? (
            <RegimeStudioChart candles={candles} detector={res?.detector} answer={res?.answer}
                               masks={masks} show={show} mode={mode} height={460} />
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
    </div>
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
