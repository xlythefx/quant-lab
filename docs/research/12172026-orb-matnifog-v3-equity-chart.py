"""ORB Matnifog V3 billing chart grid (linear %, year ticks). python <this> <equity.json> <out.png> <rows>"""
import json, sys
from datetime import datetime, timezone
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.ticker import FuncFormatter
E = json.load(open(sys.argv[1])); OUTPNG = sys.argv[2]; NR = int(sys.argv[3])
OWN, STD, TXT, MUTE, GRID = "#111827", "#8A929E", "#1B1F24", "#4B5563", "#E5E7EB"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 6.8})
coins = list(E)
fig, axes = plt.subplots(NR, 3, figsize=(7.4, 1.92 * NR))
for ax, c in zip(axes.flat, coins):
    for lab, col, ls, lw, z in (("default", STD, (0, (3, 2)), 0.9, 2), ("pick", OWN, "-", 1.1, 3)):
        xs = [datetime.fromtimestamp(t, tz=timezone.utc) for t, _ in E[c][lab]]
        ys = [v for _, v in E[c][lab]]
        ax.plot(xs, ys, color=col, ls=ls, lw=lw, zorder=z)
    d, k = E[c]["default"][-1][1], E[c]["pick"][-1][1]
    ax.set_title(c, loc="left", fontsize=8, fontweight="bold", color=TXT, pad=12)
    ax.text(0, 1.02, f"own {k:+,.2f}%   ·   standard {d:+,.2f}%", transform=ax.transAxes,
            fontsize=6.3, color=MUTE, va="bottom")
    ax.axhline(0, color="#9CA3AF", lw=0.6, zorder=1)
    ax.grid(axis="y", color=GRID, lw=0.5); ax.set_axisbelow(True)
    for sp in ("top", "right"): ax.spines[sp].set_visible(False)
    for sp in ("left", "bottom"): ax.spines[sp].set_color("#9CA3AF"); ax.spines[sp].set_linewidth(0.6)
    ax.tick_params(colors=MUTE, length=2, width=0.5)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:+,.0f}%" if v else "0%"))
    span = (E[c]["pick"][-1][0] - E[c]["pick"][0][0]) / 86400 / 365.25
    ax.xaxis.set_major_locator(mdates.YearLocator(1 if span < 4.5 else 2)); ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
from matplotlib.lines import Line2D
fig.legend([Line2D([], [], color=OWN, lw=1.4), Line2D([], [], color=STD, lw=1.2, ls=(0, (3, 2)))],
           ["Own settings", "Standard settings"], loc="upper center", ncol=2, frameon=False, fontsize=7.5,
           bbox_to_anchor=(0.5, 1.0))
top = 1 - 0.25 / (1.92 * NR)
fig.tight_layout(rect=(0, 0, 1, top), h_pad=1.6, w_pad=1.2)
fig.savefig(OUTPNG, dpi=220)
print("ok")
