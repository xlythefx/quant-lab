# Live trading: the four actions

When a strategy runs live, QuantLab calls its `on_candle` once per closed candle. Each action
`on_candle` returns becomes one webhook to the trading bot, carrying exactly one of these four
`action` values:

- **BUY**: open a long. `Signal(side="long", kind="entry", ...)`
- **SELL**: open a short. `Signal(side="short", kind="entry", ...)`
- **EXIT_LONG**: close the whole long. `Signal(side="long", kind="exit", ...)`
- **EXIT_SHORT**: close the whole short. `Signal(side="short", kind="exit", ...)`

There is no other action: no LONG, SHORT or CLOSE. SELL always means "open a short", never
"close a long"; closing a long is EXIT_LONG.

## What the bot receives

`{"secret", "strategy", "leverage", "action", "symbol", "sent_at"}`, with no quantity. The bot
decides the size from its own settings, so never put sizing in the strategy.

## on_candle(candle, state)

- `candle` is `{"time", "open", "high", "low", "close", "volume", "isClosed"}`. Act only when
  `candle.get("isClosed")` is True; otherwise return `None`.
- `state` is a dict the app keeps for you between candles. After every candle it is saved to disk
  as JSON, and after a restart it comes back from that JSON. So store only JSON-friendly values:
  numbers, strings, booleans, `None`, lists and dicts with string keys. No numpy arrays, no
  DataFrames, no tuples (they come back as lists), no sets.
- Keep the position in `state["pos"]`: 0 = flat, 1 = long, -1 = short. The app reads this name.
- Return `None` (no action), one `Signal`, or a list of `Signal`s in the order they must be sent.
- `Signal(side=..., kind=..., price=<the candle's close>, time=<the candle's time>, reason="...")`.
- A flip in one candle (long to short): return
  `[Signal(side="long", kind="exit", ...), Signal(side="short", kind="entry", ...)]`. EXIT_LONG is
  sent first, then SELL. In the backtest, `exit_long` and `entry_short` are both True on that
  candle.

## warmup_bars() and reset_position(state)

- `warmup_bars()`: how many past candles the indicators need. Before going live the app feeds
  recent history (500 to 1,000 candles) through `on_candle`. Return at least 500, and at least 10
  times the longest indicator length.
- `on_candle` keeps its own rolling list of the last `warmup_bars()` candles in `state`, and
  computes indicators on it.
- `reset_position(state)` must make the strategy flat (`state["pos"] = 0`) and clear per-trade
  fields (entry price, candles held). The app calls it after the warm-up, so the strategy never
  believes it holds a historical trade the bot never received.

## One set of rules, used twice

Put ALL entry and exit rules in one `_decide(...)` method. `vectorized` calls it in its loop, and
`on_candle` calls it once per candle. Never write the rules twice. That keeps the backtest and
live identical, and the live check proves it.

## What the live check compares

For every candle in the check window, it compares the ordered list of actions from the backtest
with the list `on_candle` returned. A strategy is LIVE-READY only when every candle matches,
including after the mid-window restart (the state goes through JSON and a fresh strategy object
continues). Within a candle, return the exit before the new entry.
