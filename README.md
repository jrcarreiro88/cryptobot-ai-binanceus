# CryptoBot AI — Binance.US BTC/USD Day Trader

This repository contains a live-capable, spot-only BTC/USD day-trading worker for Binance.US. Railway runs `live_trader.py` from the Dockerfile. The older `daytrader.py` is retained as a legacy paper simulator and is **not** the production entry point.

## Linked video strategy: 15-Minute Opening Range Reversal

The linked video is attributed by a third-party strategy page to The Rumers and is described there as an XAUUSD opening-range reversal. I could not retrieve the YouTube player/transcript directly. The third-party page's prose describes a daily 50-SMA bias, a first-15-minute range of at least 25% of daily ATR(14), a 5-minute reversal close across the prior candle's high/low, a stop beyond the opening/sweep extreme, and a target at the other side of the opening range. That same page also displays a Pine snippet using EMA20/EMA50 and RSI, which conflicts with its prose description. Production follows the prose rules described above, not that conflicting sample snippet. The page is an independent third-party interpretation, not a verified statement from the video creator.

BTC/USD is a 24/7 spot market, not XAUUSD with a daily market opening. This implementation therefore makes the following explicit adaptation:

- The BTC session opening anchor is 00:00 UTC. The first completed 15-minute BTC candle of each UTC day defines the opening range.
- The opening-range high-to-low span must be at least 25% of the 14-day ATR calculated from completed daily candles.
- The daily directional filter uses the latest completed daily close versus the 50-day simple moving average.
- Entries are confirmed on completed 5-minute candles. A bullish reversal candle must close above the previous 5-minute candle's high and reclaim its prior candle body.
- For a long spot entry, the stop is below the lower of the opening-range low and the post-open sweep low, with a 5-minute ATR buffer. The take-profit is the upper edge of the opening range.
- A setup is ignored unless the projected reward/risk is at least 1:1.5. The bot allows at most one entry per UTC day and retains the independent daily USD loss stop.
- Bearish signals are skipped because this Binance.US spot bot does not borrow or short BTC. No futures or leverage are used.

This is a BTC spot adaptation, not a claim of exact replication. The UTC day boundary is an engineering choice because Bitcoin has no exchange opening bell. The source description was written for XAUUSD, so its thresholds must be backtested and forward-tested on BTC/USD with actual spread, fees, slippage, and exchange minimums before live capital is exposed.

## Production mode and safety gates

The production service is configured for `BOT_MODE=live`, `DRY_RUN=false`, and `LIVE_TRADING_ENABLED=true`. It will **not** submit orders until both `BINANCEUS_API_KEY` and `BINANCEUS_API_SECRET` are provided as Railway service secrets. When credentials are missing it stays online in setup-wait mode and the dashboard health endpoint remains available.

Use a Binance.US **system-generated HMAC Exchange API key** with Spot Trading enabled and **withdrawals disabled**. Do not put API keys in GitHub, source code, chat messages, or a public dashboard. Store them only in Railway Variables. Use IP restrictions where the deployment's outbound IP setup permits it.

Risk defaults (all configurable as Railway variables):

- BTC/USD spot only; no margin, leverage, shorts, transfers, or withdrawals.
- Maximum order: USD 10.
- Maximum bot exposure: USD 20.
- Daily realized-loss stop: USD 5; the pause resets at the next UTC day boundary.
- Maximum estimated risk per trade: USD 0.50, further capped by the USD 10 order and USD 20 exposure limits.
- 15-minute Opening Range Reversal: UTC opening range, daily SMA50 bias, daily ATR14 expansion filter, 5-minute reversal trigger, structural stop, opening-range target, minimum 1:1.5 reward/risk, and at most one entry per UTC day.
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
