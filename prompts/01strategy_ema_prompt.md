Build an independent Python + DhanHQ rule-based NSE equity trading application using an EMA Crossover strategy.

INSTRUMENTS AND CONFIGURATION

Trade NSE equity stocks only. No options, futures or crypto.
Read the stock universe from .env: support a comma-separated STOCK_WATCHLIST and optionally a verified NIFTY50/NIFTY100 universe selector. Default to manual/custom selection.

Make timeframe, EMA periods, ATR period, stop-loss multiplier, target R multiple, trailing-stop activation, maximum holding candles, trading hours, capital, risk and position limits configurable.
Defaults: 5-minute candles; EMA 9, 21 and 50; ATR 14; stop 1.5 ATR; target 2R; begin optional trailing after 1R; maximum hold 12 completed candles; exit by 15:15 IST.
SIGNALS


Long entry only when EMA9 crosses above EMA21 on a completed candle and close is above EMA50.
Exit on the opposite EMA9/EMA21 cross, stop-loss, target, maximum holding period or mandatory end-of-day exit.
Do not add short selling unless separately requested in this strategy file.
IMPLEMENTATION

Read and follow prompts/Dhan_common_prompt.md in full before coding. Treat it as mandatory shared requirements.
Implement exactly the four deliverable files required by the common prompt: main.py, .env, requirements.txt, README.md.
Resolve symbols/security IDs from verified current Dhan instrument data; never hardcode them.
Keep all strategy and instrument settings configurable in .env.
Implement BACKTEST, PAPER and explicitly confirmed LIVE modes, with all common risk, cost, logging, recovery and broker-safety requirements.
README must include this complete strategy prompt and the common prompt content or a clear complete copy of it, plus formulas, examples and operating instructions.
Do not claim backtest or live validation unless actually performed.
Mandatory final instruction: Before coding, confirm that prompts/Dhan_common_prompt.md exists and has been read completely. If it is missing, stop and ask for it; do not silently proceed using assumptions. Then implement this strategy-specific application while satisfying every applicable common requirement. Do not create a GitHub repository unless explicitly instructed; use the repository name and URL above as the intended destination metadata.

