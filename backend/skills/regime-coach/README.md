# Regime Coach — instructions for the AI in Market Lab → Regime Studio

These files are the coach's system prompt. `services/regime_coach.py` reads every
`.md` file here except this README, in file-name order, on every message. It adds the
detector slider list from `services/strategies/trend_regimes.py` after them. To change
how the coach behaves, edit these files; no code change or restart is needed.

Keep each file free of anything that changes per message (dates, the chart's coin):
the system prompt must stay byte-identical for a whole conversation. The coin, the
settings on screen and the trial count ride in each user message instead.

- `01-how-to-behave.md`: who the user is, tone, formatting.
- `02-honest-tuning.md`: the research rules (Tune only, plateau not spike, count trials).
- `03-tools.md`: what each tool returns and how to read it.
