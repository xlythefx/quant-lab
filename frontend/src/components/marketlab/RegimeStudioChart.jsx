import { useEffect, useMemo, useRef, useState } from "react";
import { createChart, CrosshairMode } from "lightweight-charts";
import { fmtDateLong, fmtNum } from "../../services/format.js";

/**
 * Regime Studio chart: OHLC candles colored by the detector (soft background bands,
 * or the candles themselves), plus two thin strips underneath — the hindsight
 * answer key and the detector — so mismatches are easy to spot.
 *
 * Everything is positioned by candle INDEX (logical coordinates), so bands are
 * contiguous and line up exactly with the candles.
 *
 * Props:
 *   candles:  { time[], open[], high[], low[], close[] }   (columns)
 *   detector, answer: [[start, endExclusive, "up"|"side"|"down"], ...]  (view indices)
 *   masks:    [{ from, to|null, kind: "holdout"|"check", label }]  colors hidden there
 *   show:     { up, side, down }   which colors to draw
 *   mode:     "background" | "candles"
 *   markers:  lightweight-charts markers ({time, position, color, shape}), sorted by time
 */
export const STUDIO_COLORS = { up: "#22c55e", side: "#94a3b8", down: "#ef4444" };
export const STUDIO_LABELS = { up: "Up", side: "Sideways", down: "Down" };
const NAME = [null, "up", "side", "down"];
const CODE = { up: 1, side: 2, down: 3 };
const NEUTRAL_UP = "#cbd5e1";
const NEUTRAL_DOWN = "#475569";
const STRIP_H = 10;

function rgba(hex, a) {
  const r = parseInt(hex.slice(1, 3), 16), g = parseInt(hex.slice(3, 5), 16), b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r},${g},${b},${a})`;
}

// segments -> per-candle code (0 = no color), with masked ranges and hidden colors removed
function lookup(segs, n, masks, show) {
  const a = new Int8Array(n);
  for (const [s, e, l] of segs || []) if (show[l]) a.fill(CODE[l], s, Math.min(e, n));
  for (const m of masks || []) a.fill(0, Math.max(0, m.from), m.to == null ? n : Math.min(m.to, n));
  return a;
}

function runs(a) {
  const out = [];
  let s = 0;
  for (let i = 1; i <= a.length; i++) {
    if (i === a.length || a[i] !== a[s]) {
      if (a[s]) out.push([s, i, a[s]]);
      s = i;
    }
  }
  return out;
}

const HATCH = "repeating-linear-gradient(45deg, rgba(148,163,184,0.10) 0 6px, transparent 6px 12px)";

function fmtStamp(t) {
  const d = new Date(t * 1000);
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  return `${fmtDateLong(t)} ${hh}:${mm} UTC`;
}

export default function RegimeStudioChart({
  candles, detector, answer, masks = [], show = { up: true, side: true, down: true },
  mode = "background", height = 460, markers = [],
}) {
  const wrapRef = useRef(null);
  const chartBoxRef = useRef(null);
  const bandsRef = useRef(null);
  const stripsRef = useRef(null);
  const chartRef = useRef(null);
  const seriesRef = useRef(null);
  const dataKeyRef = useRef(null);
  const markersRef = useRef(markers);
  const drawRef = useRef(() => {});
  const [hover, setHover] = useState(null);

  const n = candles?.time?.length || 0;
  const det = useMemo(() => lookup(detector, n, masks, show), [detector, n, masks, show]);
  const ans = useMemo(() => lookup(answer, n, masks, show), [answer, n, masks, show]);
  const detRuns = useMemo(() => runs(det), [det]);
  const ansRuns = useMemo(() => runs(ans), [ans]);
  // raw (unfiltered) codes for the hover readout
  const detRaw = useMemo(() => lookup(detector, n, masks, { up: 1, side: 1, down: 1 }), [detector, n, masks]);
  const ansRaw = useMemo(() => lookup(answer, n, masks, { up: 1, side: 1, down: 1 }), [answer, n, masks]);

  // ---- overlay drawing (bands, strips, masks) ----
  drawRef.current = () => {
    const chart = chartRef.current, bands = bandsRef.current, strips = stripsRef.current;
    if (!chart || !bands || !strips) return;
    bands.innerHTML = "";
    strips.innerHTML = "";
    const ts = chart.timeScale();
    const vr = ts.getVisibleLogicalRange();
    if (!vr || !n) return;
    const paneW = ts.width();
    const axisH = ts.height();
    bands.style.bottom = `${axisH}px`;
    bands.style.width = `${paneW}px`;
    strips.style.width = `${paneW}px`;

    // The library only maps WHOLE candle indices (a fractional one returns 0), and the
    // mapping is linear — so measure candles 0 and 1 once and place every edge from that.
    const c0 = ts.logicalToCoordinate(0), c1 = ts.logicalToCoordinate(1);
    if (c0 == null || c1 == null) return;
    const sp = c1 - c0;
    const edge = (i) => c0 + (i - 0.5) * sp;          // left edge of candle i
    const box = (layer, s, e, top, h, background, extra) => {
      if (e - 0.5 < vr.from || s - 0.5 > vr.to) return null;
      let x0 = edge(s), x1 = edge(e);
      x0 = Math.max(0, x0);
      x1 = Math.min(paneW, x1);
      if (x1 <= x0) return null;
      const d = document.createElement("div");
      d.style.cssText = `position:absolute;left:${x0}px;width:${Math.max(1, x1 - x0)}px;` +
        `top:${top};height:${h};background:${background};pointer-events:none;${extra || ""}`;
      layer.appendChild(d);
      return d;
    };

    if (mode === "background") {
      // Sideways is fainter so the trends stand out even when most candles are Sideways.
      for (const [s, e, c] of detRuns) box(bands, s, e, "0", "100%", rgba(STUDIO_COLORS[NAME[c]], c === CODE.side ? 0.07 : 0.18));
    }
    for (const [s, e, c] of ansRuns) box(strips, s, e, "0px", `${STRIP_H}px`, STUDIO_COLORS[NAME[c]]);
    for (const [s, e, c] of detRuns) box(strips, s, e, `${STRIP_H + 3}px`, `${STRIP_H}px`, STUDIO_COLORS[NAME[c]]);

    for (const m of masks) {
      const to = m.to == null ? n : m.to;
      const d = box(bands, m.from, to, "0", "100%", HATCH, "border-left:1px dashed rgba(148,163,184,0.5);");
      if (d) {
        const lab = document.createElement("div");
        lab.textContent = m.label;
        lab.style.cssText = "position:absolute;top:6px;left:8px;font-size:11px;color:#94a3b8;white-space:nowrap;";
        d.appendChild(lab);
      }
      box(strips, m.from, to, "0px", `${2 * STRIP_H + 3}px`, HATCH);
    }
  };

  // ---- build the chart once ----
  useEffect(() => {
    const el = chartBoxRef.current;
    const chart = createChart(el, {
      layout: { background: { color: "transparent" }, textColor: "#9ca3af",
                fontFamily: "JetBrains Mono, ui-monospace, monospace" },
      grid: { vertLines: { color: "rgba(31,32,48,0.6)" }, horzLines: { color: "rgba(31,32,48,0.6)" } },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: "#1f2030" },
      timeScale: { borderColor: "#1f2030", timeVisible: true, secondsVisible: false,
                   rightOffset: 4, minBarSpacing: 0.02 },
      autoSize: true,
    });
    const series = chart.addCandlestickSeries({
      upColor: NEUTRAL_UP, downColor: NEUTRAL_DOWN, borderUpColor: NEUTRAL_UP,
      borderDownColor: NEUTRAL_DOWN, wickUpColor: NEUTRAL_UP, wickDownColor: NEUTRAL_DOWN,
    });
    chartRef.current = chart;
    seriesRef.current = series;
    const redraw = () => drawRef.current();
    chart.timeScale().subscribeVisibleLogicalRangeChange(redraw);
    chart.subscribeCrosshairMove((p) => setHover(p?.logical == null ? null : Math.round(p.logical)));
    const ro = new ResizeObserver(() => requestAnimationFrame(redraw));
    ro.observe(wrapRef.current);
    return () => {
      ro.disconnect();
      chart.remove();
      chartRef.current = null;
      seriesRef.current = null;
    };
  }, []);

  // ---- candle data (keeps your zoom when only the colors change) ----
  // In background mode the candles don't depend on the colors, so don't re-send them.
  const candleColors = mode === "candles" ? det : null;
  useEffect(() => {
    const series = seriesRef.current, chart = chartRef.current;
    if (!series || !chart) return;
    if (!n) { series.setData([]); dataKeyRef.current = null; return; }
    const { time, open, high, low, close } = candles;
    const data = new Array(n);
    for (let i = 0; i < n; i++) {
      const p = { time: time[i], open: open[i], high: high[i], low: low[i], close: close[i] };
      if (candleColors && candleColors[i]) {
        const col = STUDIO_COLORS[NAME[candleColors[i]]];
        p.color = col; p.borderColor = col; p.wickColor = col;
      }
      data[i] = p;
    }
    const key = `${n}:${time[0]}:${time[n - 1]}`;
    const ts = chart.timeScale();
    if (key === dataKeyRef.current) {
      const vr = ts.getVisibleLogicalRange();
      series.setData(data);
      if (vr) ts.setVisibleLogicalRange(vr);
    } else {
      series.setData(data);
      ts.fitContent();
      dataKeyRef.current = key;
    }
    series.setMarkers(markersRef.current || []);
    drawRef.current();
  }, [candles, n, candleColors]);

  // ---- Buy / Sell marks from "Trade it" ----
  useEffect(() => {
    markersRef.current = markers;
    seriesRef.current?.setMarkers(markers || []);
  }, [markers]);

  // ---- colors changed without new candles ----
  useEffect(() => { drawRef.current(); }, [detRuns, ansRuns, masks, mode]);

  const h = hover != null && hover >= 0 && hover < n ? hover : null;
  const labelOf = (code) => (code ? STUDIO_LABELS[NAME[code]] : "hidden");

  return (
    <div ref={wrapRef} className="w-full">
      <div className="h-5 text-[11px] font-mono text-muted flex flex-wrap gap-x-4">
        {h != null ? (
          <>
            <span className="text-text">{fmtStamp(candles.time[h])}</span>
            <span>O {fmtNum(candles.open[h])} H {fmtNum(candles.high[h])} L {fmtNum(candles.low[h])} C {fmtNum(candles.close[h])}</span>
            <span>Detector: <b style={{ color: detRaw[h] ? STUDIO_COLORS[NAME[detRaw[h]]] : undefined }}>{labelOf(detRaw[h])}</b></span>
            <span>Answer key: <b style={{ color: ansRaw[h] ? STUDIO_COLORS[NAME[ansRaw[h]]] : undefined }}>{labelOf(ansRaw[h])}</b></span>
          </>
        ) : (
          <span>Hover the chart for details · scroll to zoom · drag to pan</span>
        )}
      </div>
      <div className="relative w-full" style={{ height }}>
        <div ref={chartBoxRef} className="absolute inset-0" />
        <div ref={bandsRef} className="absolute left-0 top-0 pointer-events-none z-[2] overflow-hidden" />
      </div>
      <div className="relative w-full mt-1" style={{ height: 2 * STRIP_H + 3 }}>
        <div ref={stripsRef} className="absolute left-0 top-0 h-full overflow-hidden" />
        <div className="absolute right-0 top-0 h-full w-16 text-[9px] leading-[10px] text-muted text-right pr-1">
          <div style={{ height: STRIP_H + 3 }}>answer key</div>
          <div>detector</div>
        </div>
      </div>
    </div>
  );
}
