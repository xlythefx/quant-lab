# The strategy file (what the backtest needs)

One Python file per strategy, saved as `services/strategies/<id>.py`.

## Layout

- `<id>` is a lowercase slug: letters, digits and underscores, 3 to 41 characters, starting with a
  letter. It MUST equal `META.id` and the `strategy_id` you pass to the tool.
- Import only `numpy`, `pandas`, `math`, `typing`, `datetime`, and names from
  `services.strategies.base`. No other imports, no file or network access.
- Define one class that subclasses `Strategy`, with:
  - `PARAM_SCHEMA`: a list of `ParamSpec`, one per setting the user can change;
  - `META = StrategyMeta(id=..., name=..., description=..., schema=PARAM_SCHEMA)`. You can add
    `guide="..."`: a plain-English "how it works" (short paragraphs; lines starting with `- `
    become bullets);
  - optional `OVERLAYS`: a list of `OverlaySpec(key, label, from_column=..., color=..., line_width=...)`
    lines drawn on the chart;
  - `vectorized(self, df)` for the backtest;
  - `on_candle(self, candle, state)`, `warmup_bars(self)` and `reset_position(self, state)` for
    live trading (see `03-live-actions`).
- Settings are in `self.p`, a dict already filled with the defaults.

## Settings (ParamSpec)

`ParamSpec(name, ParamType.X, default, min=..., max=..., step=..., group="...", description="...")`

Types: `INT`, `FLOAT`, `BOOL`, `SIDES` (a dict like `{"long": True, "short": False}`), and `SELECT`
(pass `options=[{"value": ..., "label": ...}, ...]`).

Every strategy MUST include:

- `sides` (SIDES): which directions may trade;
- `risk_pct` (FLOAT, default 3.0) and `contracts` (INT, default 1). The backtest sizes trades
  itself (crypto uses `risk_pct`, futures use `contracts`) and live size is set by the trading
  bot. Never size positions in the code.

Don't add a `pyramiding` setting: these strategies hold one position at a time.

## vectorized(df)

- `df` has the columns `time` (epoch seconds, UTC, the candle's OPEN time), `open`, `high`, `low`,
  `close` and `volume`: one row per closed candle, oldest first.
- Return a copy of `df` (same rows, same order: never drop, sort or reindex) with these columns
  added:
  - `entry_long`, `entry_short`, `exit_long`, `exit_short`: booleans, True on the candle where
    that action happens;
  - `stop_price`: always `np.nan` (see "Stop-losses" below);
  - one column per `OverlaySpec.from_column`.
- The backtest acts on a True at the NEXT candle's open: a signal seen at the close of candle i
  fills at the open of candle i+1. This is also what live trading does.
- Emit clean edges: an entry only when flat, an exit only when in that position. Walk the
  position in a plain loop that calls the SAME `_decide` method as `on_candle` (see
  `04-template`). That shared method is what keeps the backtest and live identical.

## No look-ahead

The value at candle i may use only candles 0..i. Use `.rolling()`, `.shift(1)`,
`.ewm(adjust=False)`. Never use `.shift(-1)`, centred windows, smoothing that looks forward, or
statistics over the whole series (`df["close"].mean()`, full-history percentiles or ranks).

## Indicators that match live

`on_candle` recomputes indicators on a limited window of recent candles (`warmup_bars()` long).
To give the same values as the backtest:

- prefer fixed-window indicators: `rolling(n).mean()`, `.std(ddof=0)`, `.max()`, `.min()`,
  volume-weighted averages. Given a window at least `n` long, they come out the same;
- recursive indicators (EMA, Wilder RSI and ATR via `.ewm(alpha=1/n, adjust=False)`) depend a
  little on where they start, so make `warmup_bars()` at least 10 times their length.

## Stop-losses

Live trading only sees closed candles, so it cannot fill a stop in the middle of a candle the way
a backtest could. Keep `stop_price` as `np.nan` and write any stop as a close-based exit inside
`_decide` (e.g. exit the long when the close is X% below the entry price). The backtest then exits
at the next open after that close, which is exactly what live does.

## Time of day and weekdays

Candle times are UTC. Minutes since midnight: `(t % 86400) // 60`. Weekday: `(t // 86400 + 3) % 7`
(Monday = 0). Or `datetime.fromtimestamp(t, tz=timezone.utc)`.
