# ANN Strategy V3 on 7 more coins: walk-forward + one sealed-year check (Dec 11, 2026)

Asked for: S, ZEC, DUSK, MTL, BNB, SAND and POL on Nexa staging. For each coin, find the direction (both,
long only, short only), the Fade % ("spike") and the volume check. Then report the best settings even
where the test fails, so they can be watched live.

Script: [12112026-ann-v3-7-coins-walkforward.py](12112026-ann-v3-7-coins-walkforward.py).
Full results: [12112026-ann-v3-7-coins-walkforward.json](12112026-ann-v3-7-coins-walkforward.json).

## Method

The method is the same as the Dec 10 test on BTC / ETH / BNB / RUNE (memory `ann-v3-walkforward`).
The script reproduces that test's zero-cost BTC numbers exactly: both sides 1.20, long only 1.59, short only 0.12.

- **Simulation:** V3's own signal code. The signal is read at the 15m close and filled at the next open,
  at 1x position size.
- **Grid:** Fade 0 and 5–25, volume check 1x or off, and three directions (both, long only, short only).
- **Walk-forward:** anchored training, at least 2 years. Test windows are 6 months each. In each window
  the Fade % is picked by plateau score: the mean of that Fade % and the 2 grid steps on each side.
- **Research data:** spot prices up to Nov 05, 2025 only.
- **New since Dec 10: costs.** Choices are made at real fees, 0.05% per order (Binance futures taker).
  Results are also shown at zero cost, and at 0.25% per order, which is roughly what Binance **demo**
  charges (memory `thin-coins-demo-vs-live`).
- **Choice rule, fixed before the sealed run:** take the best test Sharpe at real fees. When another
  option is within 0.10 of it and has both a higher return and a smaller drawdown, take that one instead.
  This rule changed two coins:
  - DUSK: both sides with the volume check off (Sharpe 0.96) became long only with it on (0.95, a third
    of the trades, −69% vs −97% drawdown).
  - MTL: both sides (0.39) became long only (0.33, −4.9% vs −25.1% a year).
- **Sealed year:** the settings were fixed first. Then the sealed period (Nov 06, 2025 onward) was run
  **once**, on spot up to the end of the local data (Oct 2026) and on Binance **futures** up to Dec 11, 2026.
  Futures prices are what the live rules read. Futures candles were downloaded on 191, since exchange
  calls are not made from the office PC.
- **Data notes:**
  - S before Jan 2025 is Fantom (FTM), and POL before Sep 2024 is MATIC. Both were 1-for-1 swaps, so
    the price continues across the swap.
  - SAND has two early extreme candles (listing day, and a +113% pump on Jan 21, 2021). Both are in
    training only. A move of more than 100% against the position counts as a wipe-out.

## Results

The settings are the same for every coin: **long only, volume check on (1x)**. Long only beat both sides
on every coin at real fees, and short only lost money on every coin.

All returns are at 1x, compounded. Real fees means 0.05% per order.

| Coin | Fade % | Walk-forward test, real fees (a year) | Positive test windows | Last 13 months, futures, real fees | Same, zero cost | Holding the coin | Verdict |
|---|---|---|---|---|---|---|---|
| S | 13 | +36.5%, Sharpe 0.79, drawdown −81.5% | 3 / 9 | **+17.0%**, Sharpe 0.54, drawdown −50.3% | +68.1% | −80.5% | Pass |
| ZEC | 13 | −16.9%, Sharpe 0.08 | 3 / 9 | **+166.0%**, Sharpe 1.38, drawdown −54.7% | +299.9% | +51.0% | Walk-forward fail, recent pass |
| DUSK | 12 | +59.0%, Sharpe 0.95, drawdown −69.0% | 7 / 9 | **−69.7%**, Sharpe −0.81 | −52.0% | −0.9% | Fail |
| MTL | 18 | −4.9%, Sharpe 0.33 | 3 / 8 | **−48.5%** | −28.0% | −57.1% | Fail |
| BNB | 10 (= live now) | +23.4%, Sharpe 0.66 | 6 / 12 | **−48.0%**, Sharpe −1.69 | −26.3% | −53.6% | Fail |
| SAND | 19 | −15.0%, Sharpe 0.06 | 2 / 6 | **−65.8%** | −50.0% | −84.6% | Fail |
| POL | 25 (top of the grid) | −25.6%, Sharpe −0.06 | 5 / 9 | **−62.9%** | −45.3% | −63.1% | Fail |

- **Demo costs (0.25% per order):** every coin loses heavily in both periods (−48% to −95% over the last
  13 months). On Nexa staging, which is demo, all of these will look much worse than they would live.
  The 4 live V3 coins on Dannel 2 had 119 closed trades from Nov 25 to Dec 11, 2026, for +$17.65 in total.
- **BNB:** the walk-forward picked exactly the live BNB setting (long only, Fade 10, volume 1x). The sealed
  year was opened for BNB with it, and it failed. Pixel Alpha's sub-master (real money) trades BNB with
  these settings since Dec 11.
- **Sealed year still closed:** the sealed year was NOT opened for BTC, ETH or RUNE.
