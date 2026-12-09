# CryptoBot AI — Binance.US paper worker

This service continuously reads public Binance.US Spot candles and logs a multi-timeframe experimental signal. It is PAPER-ONLY: it does not contain exchange order-placement calls and cannot place live trades.

## Safety defaults
- `PAPER_TRADING=true`
- `LIVE_TRADING=false` (the process exits if set to true)
- Virtual starting balance: $25
- Maximum simulated position: $5
- Daily simulated loss stop: $1
- Symbols: BTC/USD, ETH/USD
- Timeframes: 1m, 5m, 15m, 1h, 4h
- Scan interval: 60 seconds (minimum 30)

The signal is an experimental demonstration, not a validated strategy or financial advice. Candle patterns and indicators do not guarantee profits or prevent losses.

## Railway
Use the Dockerfile builder, mount a persistent volume at `/data`, and set the variables above. The worker persists its paper ledger at `/data/state.json`. Keep the Binance.US API key out of this paper-only deployment; public market data does not require credentials.

## Environment variables
`PAPER_TRADING`, `LIVE_TRADING`, `SYMBOLS`, `SCAN_INTERVAL_SECONDS`, `PAPER_BALANCE_USD`, `MAX_POSITION_USD`, `DAILY_LOSS_LIMIT_USD`, `STATE_PATH`.
