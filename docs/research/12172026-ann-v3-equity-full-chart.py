"""Grid of ANN V3 full-history equity curves on a log scale; the axis shows how many times the money grew (x1 = start).
  python 12172026-ann-v3-equity-full-chart.py <equity.json> <out.png> <rows>"""
import json, sys
from datetime import datetime, timezone
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.ticker import FuncFormatter, LogLocator, NullFormatter
E = json.load(open(sys.argv[1])); OUTPNG = sys.argv[2]; NR = int(sys.argv[3])
OWN, STD, TXT, MUTE, GRID = "#111827", "#8A929E", "#1B1F24", "#4B5563", "#E5E7EB"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 6.8})
def lab(m, _):
    return f"\u00d7{m:,.0f}" if m >= 1 else f"\u00d7{m:g}"
fig, axes = plt.subplots(NR, 3, figsize=(7.4, 1.92 * NR))
for ax, c in zip(axes.flat, list(E)):
    for k, col, ls, lw, z in (("default", STD, (0, (3, 2)), 0.9, 2), ("pick", OWN, "-", 1.1, 3)):
        xs = [datetime.fromtimestamp(t, tz=timezone.utc) for t, _ in E[c][k]]
        ys = [1 + v / 100 for _, v in E[c][k]]
        ax.plot(xs, ys, color=col, ls=ls, lw=lw, zorder=z)
    d, k = E[c]["default"][-1][1], E[c]["pick"][-1][1]
    ax.set_yscale("log")
    ax.yaxis.set_major_locator(LogLocator(base=10)); ax.yaxis.set_minor_formatter(NullFormatter())
    ax.yaxis.set_major_formatter(FuncFormatter(lab))
    ax.set_title(c, loc="left", fontsize=8, fontweight="bold", color=TXT, pad=12)
    ax.text(0, 1.02, f"own {k:+,.2f}%   ·   standard {d:+,.2f}%", transform=ax.transAxes, fontsize=5.5, color=MUTE, va="bottom")
    ax.axhline(1, color="#9CA3AF", lw=0.6, zorder=1)
    ax.grid(axis="y", color=GRID, lw=0.5); ax.set_axisbelow(True)
    for sp in ("top", "right"): ax.spines[sp].set_visible(False)
    for sp in ("left", "bottom"): ax.spines[sp].set_color("#9CA3AF"); ax.spines[sp].set_linewidth(0.6)
    ax.tick_params(colors=MUTE, length=2, width=0.5, labelsize=6.0)
    ax.xaxis.set_major_locator(mdates.YearLocator(2)); ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
from matplotlib.lines import Line2D
fig.legend([Line2D([], [], color=OWN, lw=1.4), Line2D([], [], color=STD, lw=1.2, ls=(0, (3, 2)))],
           ["Own settings", "Standard settings"], loc="upper center", ncol=2, frameon=False, fontsize=7.5, bbox_to_anchor=(0.5, 1.0))
fig.tight_layout(rect=(0, 0, 1, 1 - 0.25 / (1.92 * NR)), h_pad=1.6, w_pad=1.2)
fig.savefig(OUTPNG, dpi=220); print("ok")
