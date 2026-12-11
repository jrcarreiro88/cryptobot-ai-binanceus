# CryptoBot AI — Binance.US BTC/USD Day Trader

This repository contains a live-capable, spot-only BTC/USD day-trading worker for Binance.US. Railway runs `live_trader.py` from the Dockerfile. The older `daytrader.py` is retained as a legacy paper simulator and is **not** the production entry point.

## Production mode and safety gates

The production service is configured for `BOT_MODE=live`, `DRY_RUN=false`, and `LIVE_TRADING_ENABLED=true`. It will **not** submit orders until both `BINANCEUS_API_KEY` and `BINANCEUS_API_SECRET` are provided as Railway service secrets. When credentials are missing it stays online in setup-wait mode and the dashboard health endpoint remains available.

Use a Binance.US **system-generated HMAC Exchange API key** with Spot Trading enabled and **withdrawals disabled**. Do not put API keys in GitHub, source code, chat messages, or a public dashboard. Store them only in Railway Variables. Use IP restrictions where the deployment's outbound IP setup permits it.

Risk defaults (all configurable as Railway variables):

- BTC/USD spot only; no margin, leverage, shorts, transfers, or withdrawals.
- Maximum order: USD 10.
- Maximum bot exposure: USD 20.
- Daily realized-loss stop: USD 5; the pause resets at the next UTC day boundary.
- 5-minute closed-candle entries with 15-minute trend confirmation; EMA 9/21, RSI(14), MACD histogram, VWAP, volume and ATR(14).
- Target: 2% above entry; protective stop: 1.5 ATR below entry.
- A market buy uses `quoteOrderQty`; after fill reconciliation, the worker places a Binance.US OCO sell with an exchange-hosted take-profit limit and stop-market leg.
- If OCO protection cannot be confirmed, the worker attempts an emergency market exit and pauses. If order submission has an ambiguous network outcome, it reconciles by client order ID and does not blindly retry a buy.
- One bot position at a time. Existing open BTCUSD orders/OCOs block new entries to avoid conflicting with manual orders.
- Order intents, fills, events, state and daily P&L are persisted in SQLite at `/data/live_daytrader.sqlite3`; Railway must mount a persistent volume at `/data`.
- The dashboard is read-only and token-protected. `/health` is available for Railway health checks.

## Railway service variables

Set these on the service (not in Git):

- `BOT_MODE=live`
- `DRY_RUN=false`
- `LIVE_TRADING_ENABLED=true`
- `BINANCEUS_API_KEY=<your system-generated API key>`
- `BINANCEUS_API_SECRET=<your API secret>`
- `DASHBOARD_TOKEN=<long random secret>`
- `MAX_ORDER_USD=10`
- `MAX_EXPOSURE_USD=20`
- `MAX_DAILY_LOSS_USD=5`
- `POLL_SECONDS=30`
- `BINANCEUS_SYMBOL=BTCUSD`
- `DB_PATH=/data/live_daytrader.sqlite3`

When the API credentials become available, the worker verifies account trading permission, market availability, exchange filters and a non-executing test order before each live entry. No first trade is guaranteed: the signal rules must be satisfied and the USD balance must meet the exchange minimum.

## Local verification

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python live_trader.py
```

Live trading is financially risky. Stops do not guarantee a fill at the stop price; market gaps, exchange outages, API restrictions, fees, liquidity and partial fills can cause losses. Monitor the service and exchange account.
