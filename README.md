# BTC Day Trader — Binance.US Spot

The sole active worker is a conservative BTC/USD day trader. It reads completed 5-minute candles for entries and completed 15-minute candles for trend confirmation. Indicators: EMA 9/21, RSI(14), MACD histogram, session VWAP, volume confirmation and ATR(14).

## Safety state
- This release is **paper-only**. It refuses startup unless `DRY_RUN=true`; it has no live order submission path.
- Hard-coded maximum simulated order: USD 10.
- Hard-coded maximum simulated position exposure: USD 20.
- Simulated wallet starts at USD 20 and persists in SQLite.
- BTC/USD only; no leverage, no withdrawals, no shorting.
- Simulated stop: 1.5 ATR; target: 2.5% gross, reserving estimated round-trip fees and 0.15% slippage per side to target approximately 2% net in the model. Exits use completed-candle OHLC and assume the stop first if both levels are touched. Fills are simulated, not exchange executions.
- Daily simulated loss stop: USD 5.
- SQLite audit/events persist at `/data/daytrader.sqlite3`.
- Exchange/network outages can interrupt scanning; 24/7 uptime is not guaranteed.

## Run
`python -m pip install -r requirements.txt`
`python -m unittest discover -s tests -v`
`python daytrader.py`

Live execution is intentionally not enabled in this release. Before live trading, a separate reviewed implementation must add exchange-hosted protective stops, reconcile partial/ambiguous fills and restarts, validate minimum notional/precision/fees, and pass Binance.US test-order and lifecycle checks. Never set `DRY_RUN=false` on this paper-only build.
