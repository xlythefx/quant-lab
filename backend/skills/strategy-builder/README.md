# Strategy Builder rules

These files are the instructions the AI Strategy Builder (the chat on the Strategy Sandbox page)
follows. The numbered files are sent to Claude, in file-name order, on every chat message. Edit
one to change how the chat behaves; no code change or restart is needed.

- `01-how-to-behave.md`: tone, the questions it asks, approvals, the live check, Pine on request.
- `02-strategy-file.md`: the Python file a strategy must be (what the backtest needs).
- `03-live-actions.md`: the four live actions (BUY, SELL, EXIT_LONG, EXIT_SHORT) and what the live
  part (`on_candle`) must return.
- `04-template.md`: one complete strategy that passes the live check. `tests/test_strategy_builder.py`
  runs it, so keep it passing.
- `05-pine-script.md`: how to write the TradingView version when the user asks for it.

This README is for people. It is not sent to the model.
