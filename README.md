# CryptoBot AI — Binance.US BTC/USD Day Trader

This repository contains a live-capable, spot-only BTC/USD day-trading worker for Binance.US. Railway runs `live_trader.py` from the Dockerfile. The older `daytrader.py` is retained as a legacy paper simulator and is **not** the production entry point.

## Linked video strategy: Fair Pricing adaptation

The requested video describes a NASDAQ futures strategy, not a crypto spot strategy. Production now uses a clearly labelled BTC/USD spot adaptation in `fair_pricing_strategy.py`, not a claim of exact futures replication:

- Entries are evaluated from completed **1-minute** candles; 5-minute context is also loaded. The reversion bias compares the prior 6-hour and 12-hour price moves and looks for the inverse direction.
- Fair price is the latest active session open. The bot checks the first 90 minutes of three configured windows: New York 09:30 ET, New York PM 14:00 ET, and an Asia proxy at 19:00 ET. The video does not specify the Asia clock time; 19:00 ET is an explicit operational assumption.
- The first five minutes can produce at most one opening-continuation trade per session when the first candle breaks prior structure and aligns with the inverse 6–12h bias.
- Reversion entries require a 1-minute bullish displacement or bullish break of structure below fair price. The target captures 80% of the remaining distance to fair price, and the stop is placed below recent structure. Entries must offer at least 1:1.5 reward/risk.
- Spot trading is long-only. Signals that would require the video's short-futures leg are skipped; the bot does not borrow or short BTC.
- After three consecutive realized losses in one session, the bot pauses entries until the next configured session. A separate daily USD loss limit also remains active.
- The video's expected-news and unexpected-news fair-price adjustments are not automated because no trusted economic-news/calendar feed is configured.

The video's 25/38 NQ points are not copied as BTC dollar points. Contract sizing and prop-firm account rules in the interview do not apply directly to a BTC/USD spot wallet. Backtest and forward-test the BTC adaptation with fees, spread, slippage and the account's actual minimum order size before relying on it.


## Production mode and safety gates

The production service is configured for `BOT_MODE=live`, `DRY_RUN=false`, and `LIVE_TRADING_ENABLED=true`. It will **not** submit orders until both `BINANCEUS_API_KEY` and `BINANCEUS_API_SECRET` are provided as Railway service secrets. When credentials are missing it stays online in setup-wait mode and the dashboard health endpoint remains available.

Use a Binance.US **system-generated HMAC Exchange API key** with Spot Trading enabled and **withdrawals disabled**. Do not put API keys in GitHub, source code, chat messages, or a public dashboard. Store them only in Railway Variables. Use IP restrictions where the deployment's outbound IP setup permits it.

Risk defaults (all configurable as Railway variables):

- BTC/USD spot only; no margin, leverage, shorts, transfers, or withdrawals.
- Maximum order: USD 10.
- Maximum bot exposure: USD 20.
- Daily realized-loss stop: USD 5; the pause resets at the next UTC day boundary.
- Maximum estimated risk per trade: USD 0.50, further capped by the USD 10 order and USD 20 exposure limits.
- 1-minute Fair Pricing entries, inverse 6-hour/12-hour bias, 90-minute session windows, fair-price reversion targets, displacement/break-of-structure triggers, and a three-consecutive-loss session stop.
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
- `MAX_RISK_PER_TRADE_USD=0.50`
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
