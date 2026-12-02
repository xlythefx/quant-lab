# TradingView version (Pine Script v6), only when the user asks

Write one complete script the user can paste into TradingView's Pine Editor, in a ```pine block.

## It must match the Python

- The same settings with the same defaults: one `input.*()` per `PARAM_SCHEMA` entry (skip
  `risk_pct` and `contracts`).
- The same indicators: `ta.sma` = `rolling(n).mean()`; `ta.ema` = `ewm(span=n, adjust=False)`;
  `ta.rsi` and `ta.atr` = Wilder smoothing (`ewm(alpha=1/n, adjust=False)`); `ta.vwma` = the
  volume-weighted rolling mean; `ta.stdev` = `rolling(n).std(ddof=0)`; `ta.highest` / `ta.lowest`
  = rolling max / min; `ta.crossover(a, b)` = `a > b and a[1] <= b[1]`.
- The same rules in the same order on each candle: exits first, then entries. Track the position
  in your own `var int posState` exactly as `_decide` does. Don't read `strategy.position_size`,
  which only changes after the next candle's fill.
- `strategy(..., overlay=true, pyramiding=1, process_orders_on_close=false)`: orders fill at the
  next candle's open, like the backtest.
- Session times: write them with an explicit `"UTC"`, e.g.
  `time(timeframe.period, "0100-0830", "UTC")`.
- A stop-loss is close-based, as in the Python. Keep the entry close in `var float entryPx` and
  exit when a close passes it. Don't use `strategy.exit(stop=...)`: it fills in the middle of a
  candle and would no longer match live.

## The four actions

- BUY: `strategy.entry("Long", strategy.long, alert_message=msg("BUY"))`
- SELL: `strategy.entry("Short", strategy.short, alert_message=msg("SELL"))`
- EXIT_LONG: `strategy.close("Long", alert_message=msg("EXIT_LONG"))`
- EXIT_SHORT: `strategy.close("Short", alert_message=msg("EXIT_SHORT"))`

On a flip, call `strategy.close` first, then `strategy.entry` for the other side, so the bot gets
EXIT_LONG and then SELL.

## The webhook message

Each `alert_message` is the JSON the bot expects:
`{"secret": ..., "strategy": ..., "leverage": "25", "action": "BUY", "symbol": "BTCUSDT"}`.
Take the secret, strategy alias and leverage from `input.*()` settings. The secret's default is
the placeholder text `<YOUR_WEBHOOK_SECRET>`: the user types the real one into the script's
settings in TradingView. Never write a real secret into the code. Use `syminfo.ticker` for the
symbol.

Tell the user how to create the alert: on the strategy, condition "Order fills only", Webhook URL
= their bot's webhook, Message = `{{strategy.order.alert_message}}`.

## Be honest about what is checked

The app checks the Python live part against the backtest automatically, but it cannot run Pine.
Tell the user to compare TradingView's List of Trades with the QuantLab backtest over the same
dates before trusting the Pine, and that small price-feed differences can move a few close calls.

## Example: the template from 04-template

```pine
//@version=6
strategy("MA Cross (template)", overlay=true, pyramiding=1, process_orders_on_close=false,
     default_qty_type=strategy.percent_of_equity, default_qty_value=3)

fastLen  = input.int(20, "Fast MA", minval=2)
slowLen  = input.int(50, "Slow MA", minval=5)
stopPct  = input.float(0.0, "Stop-loss % (0 = off)", minval=0.0, step=0.1)
useLong  = input.bool(true, "Enable longs")
useShort = input.bool(true, "Enable shorts")
secret   = input.string("<YOUR_WEBHOOK_SECRET>", "Webhook secret")
alias    = input.string("MA Cross - QuantLab", "Strategy alias")
lev      = input.int(25, "Leverage")

msg(action) =>
    '{"secret": "' + secret + '", "strategy": "' + alias + '", "leverage": "' + str.tostring(lev) +
     '", "action": "' + action + '", "symbol": "' + syminfo.ticker + '"}'

fast      = ta.sma(close, fastLen)
slow      = ta.sma(close, slowLen)
crossUp   = ta.crossover(fast, slow)
crossDown = ta.crossunder(fast, slow)

var int   posState = 0
var float entryPx  = na

// 1) exits first
if posState == 1 and (crossDown or (stopPct > 0 and close <= entryPx * (1 - stopPct / 100)))
    strategy.close("Long", alert_message=msg("EXIT_LONG"))
    posState := 0
    entryPx  := na
else if posState == -1 and (crossUp or (stopPct > 0 and close >= entryPx * (1 + stopPct / 100)))
    strategy.close("Short", alert_message=msg("EXIT_SHORT"))
    posState := 0
    entryPx  := na

// 2) then entries
if posState == 0
    if crossUp and useLong
        strategy.entry("Long", strategy.long, alert_message=msg("BUY"))
        posState := 1
        entryPx  := close
    else if crossDown and useShort
        strategy.entry("Short", strategy.short, alert_message=msg("SELL"))
        posState := -1
        entryPx  := close

plot(fast, "Fast MA", color.new(color.yellow, 0), 2)
plot(slow, "Slow MA", color.new(color.aqua, 0), 2)
```
