import { useMemo } from "react";
import { fmtInt, fmtNum, fmtPct } from "../../services/format.js";
import { holdProfile } from "../../services/holdProfile.js";

/**
 * "Hold time: winners vs losers" — used by Analytics (Trade Quality) and Walk Forward
 * (Overview, out-of-sample trades only).
 *
 * Counts POSITIONS, not single buys: a position is the first buy plus any extra buys
 * stacked onto it (pyramiding), from that first buy to the exit. Trades are grouped by
 * strategy + symbol + side + exit time, which is exactly how a stack closes in both
 * engines. Without pyramiding every trade is its own position.
 *
 * The "still open after…" table is the evidence for (or against) a time-based exit:
 * if positions still open after N hours mostly end as losers, closing at N may help.
 * It only describes what happened — a time exit changes later trades too, so it must
 * be tested as a strategy setting before it's trusted.
 */

export function fmtHours(h) {
  if (h == null || !Number.isFinite(h)) return "—";
  if (h < 1) return `${fmtInt(h * 60)} min`;
  if (h < 48) return `${fmtNum(h)} h`;
  return `${fmtNum(h / 24)} days`;
}

function stepLabel(h) {
  if (h < 24) return `${fmtInt(h)} h`;
  if (h < 168) return `${fmtInt(h / 24)} day${h === 24 ? "" : "s"}`;
  if (h < 720) return `${fmtInt(h / 168)} week${h === 168 ? "" : "s"}`;
  return "1 month";
}

function Tile({ title, value, sub, tone }) {
  const cls = tone === "profit" ? "text-profit" : tone === "loss" ? "text-loss" : "text-text";
  return (
    <div className="rounded-xl border border-line bg-bg-panel/60 p-4">
      <div className="text-[10px] uppercase tracking-wider text-muted">{title}</div>
      <div className={`text-2xl font-mono mt-1 ${cls}`}>{value}</div>
      {sub && <div className="text-xs text-muted mt-0.5 font-mono">{sub}</div>}
    </div>
  );
}

export default function HoldTimeSplit({ trades, title = "Hold time: winners vs losers", note }) {
  const p = useMemo(() => holdProfile(trades), [trades]);
  if (!p) return null;
  const ratio = p.winMed > 0 && p.lossMed != null ? p.lossMed / p.winMed : null;

  return (
    <div className="rounded-xl border border-line bg-bg-panel/40 p-4 space-y-3">
      <div>
        <div className="text-sm font-semibold text-text">{title}</div>
        <div className="text-xs text-muted">
          How long positions stay open, split by how they ended.
          {p.stacked && " A position = the first buy plus any extra buys added to it, counted from the first buy."}
          {note ? ` ${note}` : ""}
        </div>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <Tile title="Winners: typical hold" value={fmtHours(p.winMed)} tone="profit"
              sub={p.winQ3 != null ? `3 in 4 close within ${fmtHours(p.winQ3)}` : null} />
        <Tile title="Losers: typical hold" value={fmtHours(p.lossMed)} tone="loss"
              sub={p.lossQ3 != null ? `3 in 4 close within ${fmtHours(p.lossQ3)}` : null} />
        <Tile title="Losers stay open" value={ratio != null ? `${fmtNum(ratio)}×` : "—"}
              sub="as long as winners (typical)" tone={ratio != null && ratio > 1.5 ? "loss" : undefined} />
        <Tile title="Positions" value={fmtInt(p.n)}
              sub={`${fmtInt(p.nWin)} won · ${fmtInt(p.nLoss)} lost`} />
      </div>

      {p.rows.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs font-mono">
            <thead>
              <tr className="text-muted text-[10px] uppercase tracking-wider">
                <th className="text-left font-normal py-1.5 pr-3">Still open after</th>
                <th className="text-right font-normal py-1.5 px-3">Positions</th>
                <th className="text-right font-normal py-1.5 px-3">Of all</th>
                <th className="text-right font-normal py-1.5 px-3">End as winners</th>
                <th className="text-right font-normal py-1.5 px-3">Avg result / buy</th>
                <th className="text-right font-normal py-1.5 pl-3">Of all losers</th>
              </tr>
            </thead>
            <tbody>
              <tr className="border-t border-line/60 text-muted">
                <td className="py-1.5 pr-3">all positions</td>
                <td className="text-right px-3">{fmtInt(p.n)}</td>
                <td className="text-right px-3">{fmtPct(100, false)}</td>
                <td className="text-right px-3">{fmtPct(p.winRatePct, false)}</td>
                <td className={`text-right px-3 ${p.avgPctAll >= 0 ? "text-profit" : "text-loss"}`}>{fmtPct(p.avgPctAll)}</td>
                <td className="text-right pl-3">{fmtPct(100, false)}</td>
              </tr>
              {p.rows.map((r) => (
                <tr key={r.h} className="border-t border-line/60">
                  <td className="py-1.5 pr-3 text-text">{stepLabel(r.h)}</td>
                  <td className="text-right px-3">{fmtInt(r.n)}</td>
                  <td className="text-right px-3 text-muted">{fmtPct(r.share, false)}</td>
                  <td className={`text-right px-3 ${r.winPct >= 50 ? "text-profit" : "text-loss"}`}>{fmtPct(r.winPct, false)}</td>
                  <td className={`text-right px-3 ${r.avgPct >= 0 ? "text-profit" : "text-loss"}`}>{fmtPct(r.avgPct)}</td>
                  <td className="text-right pl-3 text-muted">{r.lossShare != null ? fmtPct(r.lossShare, false) : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="text-[11px] text-muted">
        How to read it: if positions still open after some hours mostly end as losers (red "End as
        winners"), a time-based close around that point may help. This table only describes what
        happened; a time-based close also changes later trades, so test it as a strategy setting
        (backtest + walk-forward) before trusting it.
      </div>
    </div>
  );
}
