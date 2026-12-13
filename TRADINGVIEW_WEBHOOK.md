# TradingView webhook — BTC 1m Blue Line strategy

This service keeps one trading strategy: `BTC_1M_SPOT_BLUE_MIDLINE_15`.

## What happens when TradingView sends an alert

1. TradingView sends a signed-by-shared-secret BUY intent to `POST /webhook`.
2. The API checks the secret, the BTC/USD symbol, the 1-minute candle timestamp, duplicate event ID, and alert age.
3. The live worker independently calculates the same Pine conditions from the matching closed Binance.US BTC/USD candle.
4. Only if the local Pine calculation also says BUY does the worker pass the entry to the existing Binance.US Spot executor.
5. The existing executor submits the real order and attaches its exchange-side OCO protection. Stop Loss, Take Profit, and breakeven are managed by the worker and Binance.US, not by a blind webhook sell.

A webhook never places a market order directly. A SELL alert is recorded for audit only; it does not sell all BTC in the account or duplicate an OCO exit.

## Railway variables

Keep the existing Binance.US credentials and live flags:
- `BINANCEUS_API_KEY`
- `BINANCEUS_API_SECRET`
- `BOT_MODE=live`
- `DRY_RUN=false`
- `LIVE_TRADING_ENABLED=true`
- `LIVE_STRATEGY_ENABLED=true`

Add `WEBHOOK_SECRET` with a unique random secret of at least 24 characters. Do not use a public/default password. Optionally set `TRADINGVIEW_ALERT_MAX_AGE_SECONDS=180`.

The webhook is fail-closed: if `WEBHOOK_SECRET` is unset or too short, requests are rejected and no TradingView entry can be queued.

## TradingView setup

1. Open the Binance.US BTC/USD symbol `BINANCEUS:BTCUSD` on a 1-minute chart. Do not use BTCUSDT or BTC/USDT; the live Binance.US worker trades `BTCUSD`.
2. Add `tradingview/BTC_1m_Blue_Line_15.pine` to the Pine Editor and add it to the chart.
3. In the strategy settings, paste the exact same `WEBHOOK_SECRET` value into **Railway webhook secret**.
4. Create an alert and choose **Any alert() function call**. Set the webhook URL to `https://YOUR-RAILWAY-DOMAIN/webhook`.
5. The Pine script builds the JSON payload with action, ticker, price, candle open timestamp, and unique event ID. Do not wrap it in a second JSON message or use the order-fill alert template.

## Strategy and execution details

The chart timeframe is 1 minute. Entry rules remain EMA 9/21 cross or close cross above the 15-candle Blue Line, RSI 50–70, and volume greater than SMA20 × 1.2. The Pine strategy retains 0.5 ATR Stop Loss, 1.0 ATR Take Profit, and breakeven at 50% of target. Blue Line exit remains disabled.

The live service keeps its existing account, exchange-filter, daily-loss, position-size and OCO safeguards. The webhook is only an authenticated transport for the same BUY signal, not a second strategy.
