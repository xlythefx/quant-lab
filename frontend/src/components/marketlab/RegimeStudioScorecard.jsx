import { useMemo, useRef, useState } from "react";
import { usePersistentState } from "../../services/usePersistentState.js";
import { marketLabRegimeStudioScorecard } from "../../services/api.js";
import { fmtInt, fmtNum, fmtPct, fmtDateStr } from "../../services/format.js";

/**
 * Regime Studio Part 3 — the scorecard: the current detector settings on many
 * coins x timeframes. Each cell = the colors traded (quick estimate, equals the
 * engine before costs) vs 20 shuffled copies of the same candles, on Tune, and on
 * Check once this scorecard's check is revealed. One request per cell.
 * Backend: regime_studio.scorecard_cell.
 */
const PRESETS = {
  "Live coins": ["BTCUSDT", "ETHUSDT", "BNBUSDT", "RUNEUSDT", "LTCUSDT", "RENDERUSDT", "QNTUSDT", "SANTOSUSDT",
                 "DEXEUSDT", "ATOMUSDT", "ASRUSDT", "COTIUSDT", "EGLDUSDT", "KAVAUSDT", "ALGOUSDT", "BATUSDT",
                 "INJUSDT", "IOTAUSDT", "IOTXUSDT", "UMAUSDT"],
  "Big 10": ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "LTCUSDT", "LINKUSDT",
             "AVAXUSDT"],
};
const TFS = ["15m", "1h", "4h"];
const SECONDS_PER_CELL = { "15m": 9, "1h": 1.6, "4h": 0.6 };   // measured on BTC, Dec 04, 2026
const VARIANTS = [["both", "Both sides"], ["long", "Longs only"], ["short", "Shorts only"]];

/** Chance that a coin with no real trends ranks at least this high among the shuffles. */
export function luckPct(beats, runs) {
  return (100 * (runs - beats + 1)) / (runs + 1);
}

const parseCoins = (txt) => [...new Set((txt || "").toUpperCase().split(/[\s,;]+/).filter(Boolean))];

export default function RegimeStudioScorecard({ symbols, datasets, method, knobs, split, onOpen }) {
  const [coinsTxt, setCoinsTxt] = usePersistentState("ql.mlab.studio.card.coins", PRESETS["Live coins"].join(", "));
  const [tfs, setTfs] = usePersistentState("ql.mlab.studio.card.tfs", ["1h", "4h"]);
  const [variant, setVariant] = usePersistentState("ql.mlab.studio.card.variant", "long");
  const [saved, setSaved] = usePersistentState("ql.mlab.studio.card.results", { sig: null, cells: {} });
  const [cardReveals, setCardReveals] = usePersistentState("ql.mlab.studio.card.reveals", 0);
  const [revealedFor, setRevealedFor] = useState(null);
  const [progress, setProgress] = useState(null);   // {done, total} while running
  const stopRef = useRef(false);

  const sig = JSON.stringify({ method, knobs, split });
  const fresh = saved.sig === sig;
  const checkShown = revealedFor === sig && fresh;
  const [period, setPeriod] = useState("tune");
  const shownPeriod = checkShown ? period : "tune";

  const have = useMemo(() => {
    const s = new Set();
    for (const d of datasets || []) s.add(`${d.symbol}|${d.timeframe}`);
    return s;
  }, [datasets]);
  const known = useMemo(() => new Set(symbols || []), [symbols]);
  const coins = parseCoins(coinsTxt);
  const unknown = coins.filter((c) => !known.has(c));
  const cells = [];
  for (const c of coins) for (const tf of TFS) if (tfs.includes(tf) && have.has(`${c}|${tf}`)) cells.push([c, tf]);
  const estSec = cells.reduce((a, [, tf]) => a + (SECONDS_PER_CELL[tf] || 2), 0);

  async function run() {
    const runSig = sig;
    const params = {
      method, knobs,
      check_start: Math.floor(Date.parse(`${split.check}T00:00:00Z`) / 1000),
      holdout_start: Math.floor(Date.parse(`${split.holdout}T00:00:00Z`) / 1000),
    };
    stopRef.current = false;
    setRevealedFor(null);
    let acc = {};
    setSaved({ sig: runSig, cells: acc });
    setProgress({ done: 0, total: cells.length });
    for (let i = 0; i < cells.length; i++) {
      if (stopRef.current) break;
      const [symbol, timeframe] = cells[i];
      let entry;
      try {
        entry = { data: await marketLabRegimeStudioScorecard({ symbol, timeframe, params }) };
      } catch (e) {
        entry = { error: e?.response?.data?.error || e.message };
      }
      acc = { ...acc, [`${symbol}|${timeframe}`]: entry };
      setSaved({ sig: runSig, cells: acc });
      setProgress({ done: i + 1, total: cells.length });
    }
    setProgress(null);
  }

  const reveal = () => {
    setRevealedFor(sig);
    setCardReveals(cardReveals + 1);
    setPeriod("check");
  };

  // ---- summary for the chosen side + period ----
  const results = fresh ? saved.cells : {};
  const rowsDone = Object.entries(results).filter(([, v]) => v.data && !v.data[shownPeriod]?.too_few);
  const summary = useMemo(() => {
    const byTf = {};
    let n = 0, luck = 0, borderline = 0, profit = 0, beatHold = 0;
    for (const [key, v] of rowsDone) {
      const p = v.data[shownPeriod];
      const s = p[variant];
      const tf = key.split("|")[1];
      byTf[tf] = byTf[tf] || { n: 0, luck: 0 };
      n++; byTf[tf].n++;
      const lp = luckPct(s.beats, s.runs);
      if (lp <= 5) { luck++; byTf[tf].luck++; } else if (lp <= 10) borderline++;
      if (s.sum_pct > 0) profit++;
      if (s.growth_pct != null && p.hold_pct != null && s.growth_pct > p.hold_pct) beatHold++;
    }
    return { n, luck, borderline, profit, beatHold, byTf };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [results, shownPeriod, variant]);

  const tfCols = TFS.filter((tf) => tfs.includes(tf));
  const coinRows = coins.filter((c) => tfCols.some((tf) => results[`${c}|${tf}`]));

  return (
    <section className="rounded-xl border border-line bg-bg-panel/60 p-5 space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="text-sm font-semibold">
          Scorecard <span className="text-muted font-normal">· these settings on many coins and timeframes</span>
        </div>
        <div className="flex items-center gap-2">
          {progress ? (
            <button onClick={() => { stopRef.current = true; }}
              className="px-3 py-1 text-xs rounded-md border border-loss/50 text-loss hover:bg-loss/10">
              Stop ({fmtInt(progress.done)} of {fmtInt(progress.total)})
            </button>
          ) : (
            <button onClick={run} disabled={!cells.length}
              className="px-4 py-1.5 rounded-md bg-accent-grad text-white text-sm font-medium disabled:opacity-40">
              {fresh && Object.keys(saved.cells).length ? "Run again" : "Run scorecard"}
            </button>
          )}
        </div>
      </div>

      <p className="text-[11px] text-muted">
        One setting that works on one coin can be luck. One that beats the shuffled copies on most coins and
        timeframes is more likely a real effect. Each cell trades the colors (before costs, same trades as the engine)
        and compares them with 20 shuffled copies of the same candles. "Chance by luck" = how often a coin with no real
        trends would rank that high. Data: each coin's longest saved file.
      </p>

      {/* ---- setup ---- */}
      <div className="grid md:grid-cols-[1fr_auto] gap-3 items-start">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
            Coins:
            {Object.keys(PRESETS).map((k) => (
              <button key={k} onClick={() => setCoinsTxt(PRESETS[k].join(", "))}
                className="px-2 py-0.5 rounded-md border border-line hover:text-text hover:border-accent-blue">{k}</button>
            ))}
          </div>
          <textarea value={coinsTxt} onChange={(e) => setCoinsTxt(e.target.value)} rows={2}
            className="w-full px-2 py-1.5 text-xs font-mono rounded-md bg-bg-panel border border-line focus:outline-none focus:border-accent-blue" />
          {unknown.length > 0 && (
            <div className="text-[11px] text-amber-400">No saved data for: {unknown.join(", ")}</div>
          )}
        </div>
        <div className="space-y-1.5 text-xs">
          <div className="flex items-center gap-3">
            {TFS.map((tf) => (
              <label key={tf} className="flex items-center gap-1 cursor-pointer select-none">
                <input type="checkbox" checked={tfs.includes(tf)}
                  onChange={() => setTfs(tfs.includes(tf) ? tfs.filter((x) => x !== tf) : [...tfs, tf])} />
                {tf}
              </label>
            ))}
          </div>
          <div className="text-[11px] text-muted">
            {fmtInt(cells.length)} cells · about {estSec < 90 ? `${fmtInt(Math.ceil(estSec))} seconds` : `${fmtNum(estSec / 60)} minutes`}
          </div>
        </div>
      </div>

      {progress && (
        <div className="h-1.5 rounded bg-bg-elev overflow-hidden">
          <div className="h-full bg-accent-blue transition-all" style={{ width: `${(100 * progress.done) / Math.max(1, progress.total)}%` }} />
        </div>
      )}

      {!fresh && Object.keys(saved.cells || {}).length > 0 && (
        <div className="text-xs rounded-md border border-amber-400/40 bg-amber-400/10 text-amber-400 px-3 py-2">
          The detector settings or dates changed since the last scorecard. Run it again to score these settings.
        </div>
      )}

      {/* ---- view switches ---- */}
      {coinRows.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <div className="flex rounded-md border border-line overflow-hidden">
            {VARIANTS.map(([v, l]) => (
              <button key={v} onClick={() => setVariant(v)}
                className={`px-2.5 py-1 ${variant === v ? "bg-accent-blue/20 text-text" : "text-muted hover:text-text"}`}>{l}</button>
            ))}
          </div>
          <div className="flex rounded-md border border-line overflow-hidden">
            <button onClick={() => setPeriod("tune")}
              className={`px-2.5 py-1 ${shownPeriod === "tune" ? "bg-accent-blue/20 text-text" : "text-muted hover:text-text"}`}>
              Tune
            </button>
            {checkShown ? (
              <button onClick={() => setPeriod("check")}
                className={`px-2.5 py-1 ${shownPeriod === "check" ? "bg-accent-blue/20 text-text" : "text-muted hover:text-text"}`}>
                Check
              </button>
            ) : (
              <button onClick={reveal} disabled={!!progress}
                className="px-2.5 py-1 text-muted hover:text-text disabled:opacity-40"
                title="Shows every coin's check period for these settings. Changing a setting hides it again.">
                Reveal check
              </button>
            )}
          </div>
          <span className="text-[11px] text-muted">
            Scorecard check looked at {fmtInt(cardReveals)} time{cardReveals === 1 ? "" : "s"}
            {" "}· Check = {fmtDateStr(split.check)} – {fmtDateStr(split.holdout)}
          </span>
        </div>
      )}

      {/* ---- summary ---- */}
      {summary.n > 0 && (
        <div className="rounded-lg border border-line bg-bg-elev/40 p-3 space-y-1 text-xs">
          <div>
            <b className="text-text">{fmtInt(summary.luck)} of {fmtInt(summary.n)}</b> cells beat every shuffled copy
            (chance by luck ≤ 5%).{" "}
            <span className="text-muted">
              With no real effect anywhere, luck alone would give about {fmtNum(summary.n / 21)}.
              {summary.borderline > 0 && ` ${fmtInt(summary.borderline)} more are borderline (≈ 10%).`}
            </span>
          </div>
          <div className="text-muted">
            Profitable before costs: {fmtInt(summary.profit)} of {fmtInt(summary.n)} · grew more than holding the coin:{" "}
            {fmtInt(summary.beatHold)} of {fmtInt(summary.n)}
            {Object.keys(summary.byTf).length > 1 && (
              <> · {Object.entries(summary.byTf).map(([tf, b]) => `${tf}: ${fmtInt(b.luck)} of ${fmtInt(b.n)} beat luck`).join(" · ")}</>
            )}
          </div>
        </div>
      )}

      {/* ---- grid ---- */}
      {coinRows.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-[10px] uppercase tracking-wider text-muted">
                <th className="text-left font-normal py-1 pr-3">Coin</th>
                {tfCols.map((tf) => <th key={tf} className="text-left font-normal py-1 px-2">{tf}</th>)}
              </tr>
            </thead>
            <tbody>
              {coinRows.map((c) => (
                <tr key={c} className="border-t border-line/50">
                  <td className="py-1.5 pr-3 font-mono">{c}</td>
                  {tfCols.map((tf) => (
                    <td key={tf} className="py-1 px-2">
                      <Cell entry={results[`${c}|${tf}`]} period={shownPeriod} variant={variant}
                            onOpen={() => onOpen(c, tf)} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          <p className="text-[11px] text-muted mt-2">
            Each cell: the trades' summed % move · how many of the 20 shuffled copies it beat · holding the coin over the
            same dates. Click a cell to open that coin on the chart.
          </p>
        </div>
      )}
    </section>
  );
}

function Cell({ entry, period, variant, onOpen }) {
  if (!entry) return <span className="text-muted">…</span>;
  if (entry.error) return <span className="text-loss" title={entry.error}>error</span>;
  const p = entry.data?.[period];
  if (!p || p.too_few) return <span className="text-muted">too little data</span>;
  const s = p[variant];
  const lp = luckPct(s.beats, s.runs);
  const badge = lp <= 5 ? "bg-profit/20 text-profit" : lp <= 10 ? "bg-amber-400/20 text-amber-400"
    : (s.beats === 0 ? "bg-loss/20 text-loss" : "bg-bg-elev text-muted");
  return (
    <button onClick={onOpen} className="text-left w-full rounded-md px-1.5 py-1 hover:bg-bg-elev/70"
      title={`Chance by luck ≈ ${fmtNum(lp)}% · ${fmtInt(s.n)} trades · shuffled median ${fmtPct(s.fake_median)}`}>
      <div className="flex items-center gap-1.5 font-mono">
        <span className={s.sum_pct > 0 ? "text-profit" : s.sum_pct < 0 ? "text-loss" : "text-muted"}>{fmtPct(s.sum_pct)}</span>
        <span className={`px-1 rounded text-[10px] ${badge}`}>{fmtInt(s.beats)}/{fmtInt(s.runs)}</span>
      </div>
      <div className="text-[10px] text-muted font-mono">
        hold {fmtPct(p.hold_pct)} · {fmtInt(s.n)} trades
      </div>
    </button>
  );
}
