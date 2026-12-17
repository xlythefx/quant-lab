"""ORB Matnifog V3 billing charts: the 15 coins of plateau run 20261216-144057-da7348, full history on saved
Binance 5m data, zero cost, 1x (risk_pct 100 = the whole account in each trade, like the ANN section).
"own" = the settings live on QuantLab (ADX, WBETH, GNO: their plateau pick; they have no futures market).
  python 12172026-orb-matnifog-v3-equity-full.py <out.json>
"""
import json, sys
from concurrent.futures import ProcessPoolExecutor
sys.path.insert(0, r"C:\Users\Xlythe\quantlab\backend")
OWN = {  # live rule params (Dec 17, 2026); {} = standard rr 1 / be_after_bars 4
    "RONINUSDT": {"rr": 3.0, "be_after_bars": 6}, "LDOUSDT": {"rr": 1.25, "be_after_bars": 3},
    "RENDERUSDT": {"rr": 3.0, "be_after_bars": 2}, "ADXUSDT": {"rr": 3.0, "be_after_bars": 3},
    "WBETHUSDT": {"rr": 3.0, "be_after_bars": 4}, "ZROUSDT": {}, "CVXUSDT": {"rr": 1.5, "be_after_bars": 3},
    "ILVUSDT": {"rr": 2.5, "be_after_bars": 1}, "RPLUSDT": {}, "GNOUSDT": {"rr": 3.0, "be_after_bars": 1},
    "EGLDUSDT": {"rr": 0.75, "be_after_bars": 3}, "GRTUSDT": {}, "POLYXUSDT": {"rr": 2.0, "be_after_bars": 6},
    "CAKEUSDT": {"rr": 1.5, "be_after_bars": 8}, "RVNUSDT": {},
}
def one(job):
    sym, lab, params = job
    from services import backtest_engine, plateau_lab
    cls = backtest_engine.get_strategy_class("orb_matnifog_v3")
    st, en = backtest_engine.symbol_floor_bounds(cls, sym)
    p = dict(params, risk_pct=100.0)
    r = backtest_engine.run("orb_matnifog_v3", sym, "5m", p, start_time=st, end_time=en,
                            risk_overrides=plateau_lab.zero_cost_risk())
    eq = r["equity"]; s = r["stats"]
    t0 = eq[0]["time"]; e0 = float(eq[0]["value"] if "value" in eq[0] else eq[0]["equity"])
    daily = {}
    for pt in eq:
        v = float(pt["value"] if "value" in pt else pt["equity"])
        daily[int(pt["time"]) // 86400] = (v / e0 - 1) * 100
    pts = [[int(t0) // 86400 * 86400 - 86400, 0.0]] + [[d * 86400, v] for d, v in sorted(daily.items())]
    return sym, lab, pts, {"ret": float(s.get("total_return_pct") or 0), "dd": float(s.get("max_drawdown_pct_peak") or 0),
                           "trades": int(s.get("trades") or 0), "sharpe": s.get("sharpe"), "start": int(t0)}
if __name__ == "__main__":
    jobs = [(c, lab, p) for c in OWN for lab, p in (("default", {}), ("pick", OWN[c]))]
    out = {c: {"params": OWN[c]} for c in OWN}
    with ProcessPoolExecutor(4) as ex:
        for sym, lab, pts, st in ex.map(one, jobs):
            out[sym][lab] = pts; out[sym][lab + "_stats"] = st
            print(sym, lab, {k: (round(v, 2) if isinstance(v, float) else v) for k, v in st.items()}, flush=True)
    json.dump(out, open(sys.argv[1], "w"))
