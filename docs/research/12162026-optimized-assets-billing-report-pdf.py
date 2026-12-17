import json, sys, os
HERE = os.path.dirname(os.path.abspath(__file__))
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable, KeepTogether, PageBreak, Image

D = json.load(open(sys.argv[1])); A = json.load(open(sys.argv[2])); M = json.load(open(sys.argv[3])); OUT = sys.argv[4]
PRICE = 10.00      # ATR Reversion V2, per asset
PRICE_ANN = 8.00   # ANN Strategy V3, per asset
PRICE_ORB = 10.00  # ORB Matnifog V3, per asset
REPORT = "QL-20261216"
HEAD = colors.HexColor("#111827"); INK = colors.HexColor("#1B1F24"); SLATE = colors.HexColor("#4B5563")
STRIPE = colors.HexColor("#F3F4F6"); SOFT = colors.HexColor("#E5E7EB"); RULE = colors.HexColor("#9CA3AF")
F, FB = "Helvetica", "Helvetica-Bold"
def st(n, **k): return ParagraphStyle(n, **k)
S = {
 "title": st("t", fontName=FB, fontSize=18, leading=22, textColor=HEAD),
 "sub": st("s", fontName=F, fontSize=9.5, leading=13, textColor=SLATE),
 "body": st("b", fontName=F, fontSize=9.2, leading=13, textColor=INK),
 "lab": st("l", fontName=FB, fontSize=8, leading=11, textColor=SLATE),
 "val": st("v", fontName=F, fontSize=9.2, leading=12.5, textColor=INK),
 "th": st("th", fontName=FB, fontSize=8, leading=10, textColor=colors.white, alignment=TA_CENTER),
 "tc": st("tc", fontName=F, fontSize=8.3, leading=10.5, textColor=INK, alignment=TA_CENTER),
 "tl": st("tl", fontName=FB, fontSize=8.3, leading=10.5, textColor=INK, alignment=TA_LEFT),
 "tr": st("tr", fontName=F, fontSize=8.3, leading=10.5, textColor=INK, alignment=TA_RIGHT),
 "totl": st("ttl", fontName=FB, fontSize=9.5, leading=12, textColor=HEAD, alignment=TA_RIGHT),
 "note": st("n", fontName=F, fontSize=8, leading=11, textColor=SLATE),
}
def pct(v): return f"{'+' if v >= 0 else '-'}{abs(v):,.2f}%"
def usd(v): return f"${v:,.2f}"

s = [Paragraph("Asset Optimization Report &amp; Billing", S["title"]), Spacer(1, 3),
     Paragraph("QuantLab · Optimized assets · ATR Reversion V2 and ANN Strategy V3 (15-minute chart) · "
               "ORB Matnifog V3 (5-minute chart)", S["sub"]), Spacer(1, 6),
     HRFlowable(width="100%", thickness=0.6, color=RULE), Spacer(1, 8)]

info = Table([
    [Paragraph("DATE", S["lab"]), Paragraph("Dec 16, 2026", S["val"])],
    [Paragraph("RATE", S["lab"]), Paragraph(f"ATR Reversion V2: {usd(PRICE)} per asset<br/>ANN Strategy V3: {usd(PRICE_ANN)} per asset<br/>ORB Matnifog V3: {usd(PRICE_ORB)} per asset", S["val"])],
], colWidths=[26 * mm, 143 * mm])
info.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                          ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
s += [info, Spacer(1, 10)]
n1, n2, n3 = len(D), len(A), len(M)
M_LIVE = {c: m for c, m in M.items() if m["status"] != "No futures market"}
M_NF = {c: m for c, m in M.items() if m["status"] == "No futures market"}
n3b, n3x = len(M_LIVE), len(M_NF)
s.append(Paragraph(
    f"This report lists the {n1 + n2 + n3} assets found and optimized in QuantLab: {n1} with ATR Reversion V2, {n2} with "
    f"ANN Strategy V3 and {n3} with ORB Matnifog V3. Each asset was given its own recommended settings. {n3x} of the "
    f"ORB Matnifog V3 assets cannot be traded (no futures market) and are not billed.", S["body"]))

def h1(t): return Paragraph(t, st("h1", fontName=FB, fontSize=11.5, leading=15, textColor=HEAD, spaceBefore=10, spaceAfter=5))
def h2(t): return Paragraph(t, st("h2", fontName=FB, fontSize=9.4, leading=12.5, textColor=HEAD, spaceBefore=4, spaceAfter=2))
def para(t): return Paragraph(t, st("pb", parent=S["body"], spaceAfter=4))
def charts(png, nrows):
    return Image(png, width=169 * mm, height=169 * mm * (1.92 * nrows) / 7.4)
CHART_NOTE = "Solid line = the asset's own settings. Dashed line = standard settings. Each chart has its own scale."

def bill_table(head, rows, widths, sub_label, sub_amount):
    data = [[Paragraph(h, S["th"]) for h in head]]
    last = len(head) - 1
    for row in rows:
        data.append([Paragraph(str(v), S["tl" if j == 1 else ("tr" if j == last else "tc")]) for j, v in enumerate(row)])
    n = len(rows)
    blank = [""] * (len(head) - 2)
    data.append(blank + [Paragraph(sub_label, S["totl"]), Paragraph(usd(sub_amount), S["totl"])])
    t = Table(data, colWidths=widths, repeatRows=1)
    cmd = [("BACKGROUND", (0, 0), (-1, 0), HEAD), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
           ("TOPPADDING", (0, 0), (-1, -1), 2.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.6),
           ("LINEBELOW", (0, n), (-1, n), 0.8, HEAD), ("BACKGROUND", (last - 1, n + 1), (-1, n + 1), STRIPE)]
    for i in range(1, n + 1):
        if i % 2 == 0: cmd.append(("BACKGROUND", (0, i), (-1, i), STRIPE))
        cmd.append(("LINEBELOW", (0, i), (-1, i), 0.25, SOFT))
    t.setStyle(TableStyle(cmd)); return t

# ---- Summary
s.append(h1("Summary"))
summ = [[Paragraph(h, S["th"]) for h in ["Strategy", "Assets", "Rate", "Amount"]],
        [Paragraph("ATR Reversion V2", S["tl"]), Paragraph(str(n1), S["tc"]), Paragraph(usd(PRICE), S["tc"]), Paragraph(usd(PRICE * n1), S["tr"])],
        [Paragraph("ANN Strategy V3", S["tl"]), Paragraph(str(n2), S["tc"]), Paragraph(usd(PRICE_ANN), S["tc"]), Paragraph(usd(PRICE_ANN * n2), S["tr"])],
        [Paragraph("ORB Matnifog V3", S["tl"]), Paragraph(str(n3b), S["tc"]), Paragraph(usd(PRICE_ORB), S["tc"]), Paragraph(usd(PRICE_ORB * n3b), S["tr"])],
        [Paragraph("ORB Matnifog V3 — no futures market", S["tl"]), Paragraph(str(n3x), S["tc"]), Paragraph(usd(0), S["tc"]), Paragraph(usd(0), S["tr"])],
        [Paragraph("TOTAL", S["totl"]), Paragraph(str(n1 + n2 + n3), S["totl"]), "", Paragraph(usd(PRICE * n1 + PRICE_ANN * n2 + PRICE_ORB * n3b), S["totl"])]]
t = Table(summ, colWidths=[60 * mm, 30 * mm, 35 * mm, 44 * mm])
t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), HEAD), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                       ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                       ("LINEBELOW", (0, 1), (-1, 3), 0.25, SOFT), ("LINEABOVE", (0, 5), (-1, 5), 0.8, HEAD),
                       ("BACKGROUND", (0, 5), (-1, 5), STRIPE)]))
s.append(t)

# ---- A. ATR Reversion V2
s.append(h1(f"A. ATR Reversion V2 — {n1} assets at {usd(PRICE)} each"))
s.append(h2("How the strategy works"))
s.append(para("ATR Reversion V2 buys a coin right after a sharp, short drop and sells when the price comes back up to its "
              "recent average. It measures a \"sharp drop\" against how much that coin normally moves, so it suits both calm "
              "and wild coins. It only buys while the bigger trend is up, holds one trade at a time, and never bets on a fall."))
s.append(h2("How the settings were found"))
s.append(para("Each coin was tested on 480 combinations of its four settings (average line, dip size, RSI length and trend "
              "line), over its full history up to Oct 18, 2025. The chosen setting is one whose neighbouring settings also do "
              "well, so it is a stable choice and not a lucky one-off."))
rows = []
for i, c in enumerate(D, 1):
    p = D[c]["params"]
    rows.append([i, c, p["vwap_length"], f'{p["atr_threshold"]:,.2f}', p["rsi_length"], p["trend_ema"],
                 pct(D[c]["default"]["ret"]), pct(D[c]["pick"]["ret"]), usd(PRICE)])
s.append(bill_table(["#", "Asset", "Average<br/>line", "Dip<br/>size", "RSI<br/>length", "Trend<br/>line",
                     "Profit<br/>standard", "Profit<br/>optimized", "Amount"], rows,
                    [8 * mm, 27 * mm, 16 * mm, 14 * mm, 15 * mm, 15 * mm, 21 * mm, 25 * mm, 28 * mm],
                    "Subtotal", PRICE * n1))
s.append(Paragraph("Average line = vwap_length · Dip size = atr_threshold · RSI length = rsi_length · Trend line = trend_ema. "
                   "Profit = backtest from each asset's first day of data to Oct 18, 2025.", S["note"]))
s.append(KeepTogether([h1("A. ATR Reversion V2 — profit over time, per asset"),
                        Paragraph(CHART_NOTE + " First day of data to Oct 18, 2025.", S["note"]), Spacer(1, 4),
                        charts(os.path.join(HERE, "12162026-atr-reversion-v2-equity-grid.png"), 5)]))

# ---- B. ANN Strategy V3
s.append(PageBreak())
s.append(h1(f"B. ANN Strategy V3 — {n2} assets at {usd(PRICE_ANN)} each"))
s.append(h2("How the strategy works"))
s.append(para("ANN Strategy V3 follows the coin's direction compared with yesterday's average price: above it means up, below "
              "it means down. When the price has run too far from yesterday's average (the fade level), it expects a snap-back "
              "instead. The volume check lets it change direction only when trading activity is at least normal."))
s.append(h2("How the settings were found"))
s.append(para("For each coin, every combination was tried: <b>both directions, long only and short only</b>; the <b>volume "
              "check on and off</b>; and <b>fade levels of 0% and 5% to 25%</b>, which makes 132 combinations per coin. The "
              "search was repeated over the coin's history in rolling 6-month test periods, each time tuning only on the data "
              "before it (a walk-forward test). Long only won on every coin, with the volume check on. "
              "The profit columns are a backtest over each coin's full history, from its first day of data to Dec 11, 2026."))
sec_b = []
rows = []
for i, c in enumerate(A, 1):
    a = A[c]
    rows.append([i, c, "Long only" if a["sides"] == "long" else a["sides"].title(), f'{a["fade"]:,.0f}%',
                 "On (1x)" if a["vol"] else "Off", pct(a["wf_ann"]), pct(a["full_std"]), pct(a["full_own"]), usd(PRICE_ANN)])
sec_b.append(bill_table(["#", "Asset", "Direction", "Fade", "Volume<br/>check", "Test result<br/>(per year)",
                     "Profit<br/>standard", "Profit<br/>optimized", "Amount"], rows,
                    [8 * mm, 23 * mm, 18 * mm, 12 * mm, 16 * mm, 20 * mm, 25 * mm, 27 * mm, 20 * mm],
                    "Subtotal", PRICE_ANN * n2))
sec_b.append(Paragraph("Test result = walk-forward test, a year. Profit = backtest from each asset's first day of data "
                   "to Dec 11, 2026: Binance spot prices up to Nov 06, 2025, Binance futures prices after. Standard = both "
                   "directions, fade 18%, volume check on. All at 1x, no costs.", S["note"]))
s.append(KeepTogether(sec_b))
s.append(h1("B. ANN Strategy V3 — profit over time, per asset"))
s.append(Paragraph(CHART_NOTE + " First day of data to Dec 11, 2026. The scale grows by ten at each step "
                   "(×10 = the money grew ten times), so long, large gains stay readable. "
                   "Standard = both directions, fade 18%, volume check on.", S["note"]))
s.append(Spacer(1, 4))
s.append(charts(os.path.join(HERE, "12172026-ann-v3-equity-grid-full-zero-cost.png"), 2))

# ---- C. ORB Matnifog V3
ORB_HEAD = ["#", "Asset", "Target", "Break-even<br/>candle", "Profit<br/>standard", "Profit<br/>optimized",
            "Biggest<br/>drop", "Status", "Amount"]
ORB_W = [8 * mm, 26 * mm, 13 * mm, 20 * mm, 19 * mm, 20 * mm, 16 * mm, 30 * mm, 17 * mm]
ORB_NOTE = ("Target = rr · Break-even candle = be_after_bars. Standard = target 1, break-even candle 4. Profit = backtest "
            "from each asset's first day of data to Dec 05, 2026, on Binance 5-minute prices, at 1x, no costs. "
            "Biggest drop = the deepest fall from a high, with its own settings.")
def orb_rows(MM, price):
    return [[i, c, f'{m["rr"]:,.2f}', m["be"], pct(m["std"]), pct(m["own"]), pct(m["dd"]), m["status"], usd(price)]
            for i, (c, m) in enumerate(MM.items(), 1)]
s.append(PageBreak())
s.append(h1(f"C. ORB Matnifog V3 — {n3b} assets at {usd(PRICE_ORB)} each"))
s.append(h2("How the strategy works"))
s.append(para("ORB Matnifog V3 marks the high and low of the first 30 minutes of the New York session (09:30–10:00). "
              "When a 5-minute candle closes below that box, it sells, with its stop at the top of the box and a profit target "
              "set as a multiple of that risk. If the price comes back above the entry after a set number of candles, it closes "
              "the trade at about break-even. It trades shorts only, once a day, on weekdays, and is out by 16:00 New York."))
s.append(h2("How the settings were found"))
s.append(para("Each coin was tested on 56 combinations of its two settings: the <b>target</b> (0.5 to 3 times the risk) and the "
              "<b>break-even candle</b> (1 to 8 candles), over its full history. The chosen setting is one whose neighbouring "
              "settings also do well, so it is a stable choice and not a lucky one-off. ZRO, RPL, RVN and GRT stay on the "
              "standard settings: their own best did not clearly beat them."))
s.append(h2("Deployed on QuantLab"))
s.append(para("These assets are already deployed on QuantLab, on Binance futures prices. Their trade signals go to the Nexa "
              "staging demo account, which receives them: each one was checked end to end with a test signal. "
              "*CVX is deployed, but Binance's demo exchange is winding CVX down, so its signals are received and not traded."))
s.append(KeepTogether([bill_table(ORB_HEAD, orb_rows(M_LIVE, PRICE_ORB), ORB_W, "Subtotal", PRICE_ORB * n3b),
                       Paragraph(ORB_NOTE, S["note"])]))
s.append(PageBreak())
s.append(h1("C. ORB Matnifog V3 — profit over time, per asset"))
s.append(Paragraph(CHART_NOTE + " First day of data to Dec 05, 2026. Where the asset uses the standard settings, the "
                   "two lines are the same.", S["note"]))
s.append(Spacer(1, 4))
s.append(charts(os.path.join(HERE, "12172026-orb-matnifog-v3-equity-grid-live.png"), 4))

# ---- D. ORB Matnifog V3, no futures market (not billed)
s.append(PageBreak())
s.append(h1(f"D. ORB Matnifog V3 — {n3x} assets with no futures market, not billed"))
s.append(para(f"These {n3x} assets were found and optimized the same way as section C, but Binance has no futures market "
              "for them, so they cannot be deployed or traded. They are listed for the record and billed at "
              f"{usd(0)}."))
s.append(KeepTogether([bill_table(ORB_HEAD, orb_rows(M_NF, 0), ORB_W, "Subtotal", 0),
                       Paragraph(ORB_NOTE, S["note"])]))
s.append(KeepTogether([h1("D. Profit over time, per asset"),
                       Paragraph(CHART_NOTE + " First day of data to Dec 05, 2026.", S["note"]), Spacer(1, 4),
                       charts(os.path.join(HERE, "12172026-orb-matnifog-v3-equity-grid-nofutures.png"), 1)]))

def page(c, doc):
    c.saveState(); w, h = A4; c.setFont(F, 7.5); c.setFillColor(SLATE)
    c.drawString(18 * mm, 10 * mm, "QuantLab · Optimized assets · Dec 16, 2026")
    c.drawRightString(w - 18 * mm, 10 * mm, f"Page {doc.page}"); c.restoreState()
SimpleDocTemplate(OUT, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
                  title="Asset Optimization Report & Billing").build(s, onFirstPage=page, onLaterPages=page)
print("wrote", OUT)
