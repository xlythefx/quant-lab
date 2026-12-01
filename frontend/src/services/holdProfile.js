/**
 * Hold-time profile of a trade list, per POSITION (first buy + any stacked buys, grouped by
 * strategy + symbol + side + exit time — how a stack closes in both engines). Pure; used by
 * components/analytics/HoldTimeSplit.jsx (Analytics + Walk Forward).
 */

const STEPS_H = [1, 2, 4, 8, 12, 24, 48, 72, 168, 336, 720];

export function holdProfile(trades) {
  const groups = new Map();
  for (const t of trades || []) {
    if (t.entry_time == null || t.exit_time == null) continue;
    const key = `${t.strategy_id || ""}|${t.symbol || ""}|${t.side}|${t.exit_time}`;
    const g = groups.get(key) || { first: t.entry_time, exit: t.exit_time, usd: 0, pct: 0, buys: 0 };
    g.first = Math.min(g.first, t.entry_time);
    g.usd += Number(t.pnl_dollars) || 0;
    g.pct += Number(t.pnl_pct) || 0;
    g.buys += 1;
    groups.set(key, g);
  }
  const pos = [...groups.values()].map((g) => ({
    hours: Math.max(0, g.exit - g.first) / 3600,
    win: g.usd > 0,
    pct: g.pct,
    buys: g.buys,
  }));
  if (!pos.length) return null;

  const q = (arr, p) => {
    if (!arr.length) return null;
    const s = [...arr].sort((a, b) => a - b);
    const i = (s.length - 1) * p;
    const lo = Math.floor(i);
    return s[lo] + (s[Math.min(lo + 1, s.length - 1)] - s[lo]) * (i - lo);
  };
  const wins = pos.filter((p) => p.win).map((p) => p.hours);
  const losses = pos.filter((p) => !p.win).map((p) => p.hours);

  const rows = [];
  for (const h of STEPS_H) {
    const still = pos.filter((p) => p.hours > h);
    if (still.length === 0) break;
    if (still.length === pos.length) continue;         // nothing has closed yet — no information
    const buys = still.reduce((a, p) => a + p.buys, 0);
    rows.push({
      h,
      n: still.length,
      share: (100 * still.length) / pos.length,
      winPct: (100 * still.filter((p) => p.win).length) / still.length,
      avgPct: still.reduce((a, p) => a + p.pct, 0) / Math.max(1, buys),
      lossShare: losses.length ? (100 * still.filter((p) => !p.win).length) / losses.length : null,
    });
  }

  const allBuys = pos.reduce((a, p) => a + p.buys, 0);
  return {
    n: pos.length,
    nWin: wins.length,
    nLoss: losses.length,
    winMed: q(wins, 0.5), winQ3: q(wins, 0.75),
    lossMed: q(losses, 0.5), lossQ3: q(losses, 0.75),
    winRatePct: (100 * wins.length) / pos.length,
    avgPctAll: pos.reduce((a, p) => a + p.pct, 0) / Math.max(1, allBuys),
    stacked: allBuys > pos.length,
    rows,
  };
}
