# BTC Day Trader — Binance.US Spot

The active worker reads completed 5-minute candles for entries and completed 15-minute candles for trend confirmation. Indicators: EMA 9/21, RSI(14), MACD histogram, session VWAP, volume confirmation and ATR(14).

## Safety state
- Production remains **paper-only** unless both `DRY_RUN=false` and `LIVE_TRADING_ENABLED=true` are explicitly set.
- Live order/exposure limits are hard-coded: maximum USD 10 per entry and USD 20 total bot exposure; one bot-owned BTC position at a time.
- BTC/USD spot only; no leverage, shorting, margin, or withdrawal calls.
- The live executor checks account trade permission, USD free balance, market depth/slippage, actual taker fee, market-order test endpoint and STOP_LOSS test endpoint before an entry.
- Live entries use MARKET with a unique client order ID. Partial fills are reconciled and the unfilled remainder is canceled before protection.
- Each filled entry is persisted before an exchange-hosted OCO SELL is submitted. The OCO pairs a take-profit LIMIT with a Binance.US STOP_LOSS market leg. The OCO is queried back and both legs must be confirmed before the bot considers the position protected.
- The target is dynamically sized to model approximately 2% net after the retrieved taker fee and 0.15% estimated slippage on each side. Actual fees, spreads, liquidity and gaps can still produce a different result.
- If USD is short, the bot may sell only the minimum free BTC needed to fund one capped entry (never more than USD 10 per conversion order), after checking bid depth and a 0.15% slippage ceiling; the remaining BTC is left untouched. It does not otherwise sell manually held BTC and never places a discretionary emergency market sell.
- Restart recovery queries the original client order ID and OCO list. Unknown, canceled, incomplete or unprotected states halt new entries. Partial OCO exits are reconciled and the residual bot position is re-protected before another entry.
- Daily realized-loss stop: USD 5.
- The exchange test-order endpoint does **not** validate an OCO list as a whole or simulate fills. A live OCO acceptance and complete real fill/exit lifecycle still require an account-level validation; this build therefore does not enable live mode in production.
- Binance.US stop orders and OCOs are exchange-hosted, but a stop-market execution can still slip during gaps or low liquidity. Protection is not a guarantee against loss.
- SQLite audit/events persist at `/data/daytrader.sqlite3`. Historical Turtle database is not read by this worker.
- Exchange/network outages can interrupt scanning; 24/7 uptime is not guaranteed.

## Run
`python -m pip install -r requirements.txt`
`python -m unittest discover -s tests -v`
`python daytrader.py`

Keep `DRY_RUN=true` and `LIVE_TRADING_ENABLED=false` until the Binance.US account-level OCO and lifecycle checks have passed. Never commit API credentials.


## Read-only dashboard
- The worker also serves a responsive Portuguese dashboard on `PORT` (default 8080).
- Set a long random `DASHBOARD_TOKEN` in Railway secrets before exposing the service. API data requires an Authorization Bearer token; the page never stores the token in browser storage.
- Dashboard API is read-only: it cannot submit, cancel, or modify orders.
- Displays BTC/USD quote, worker mode, paper/live position, bot exposure, stop/target and OCO confirmation, balances when live credentials are configured, and the latest 100 bot events.
- `/health` is a minimal unauthenticated health probe; all account/trading data is protected.
- Railway public domain must route to the dashboard port. Do not expose the dashboard without a strong token.
