# CryptoBot AI — Binance.US BTC/USD Day Trader

This repository contains a live-capable, spot-only BTC/USD day-trading worker for Binance.US. Railway runs `live_trader.py` from the Dockerfile. The older `daytrader.py` is retained as a legacy paper simulator and is **not** the production entry point.

## Integrated strategy: Neo Wilder concepts for BTC/USD spot

The production worker now uses a rules-based, long-only adaptation of the Neo Wilder concepts. It reads only completed 5-minute, 15-minute and daily candles; incomplete candles are excluded before analysis.

The signal engine combines:

- Daily SMA50: a risk-regime modifier, not an absolute intraday veto. LONG/NEUTRAL regimes require 3 of 4 independent groups; SHORT requires all 4 groups and a completed 5-minute bullish reversal.
- Market structure: non-repainting confirmed 15-minute swing highs/lows, higher-high/higher-low structure or a confirmed bullish break of structure (BOS).
- Liquidity: scans the last 16 completed 15-minute candles for sweeps of recent confirmed lows (not only the newest pivot).
- Volume Profile: anchored POC estimate using each candle's typical price and reported volume in a 48-bin histogram; still OHLCV approximation, not trade-at-price data.
- VWAP: UTC-day anchored VWAP and volume-weighted one-standard-deviation bands.
- Supply/demand and order blocks: a candle-based estimate of the last bearish 15-minute candle before a bullish BOS.
- Score: counts four less-correlated groups; POC and VWAP are combined into one value-area reclaim group so correlated signals are not double-counted.
- Entry confirmation: completed bullish 5-minute reversal and a POC or VWAP reclaim.

A BUY signal requires the regime-adjusted score, a confirmed 5-minute bullish reversal, and projected reward/risk of at least 1:1.5. The structural stop is placed below the recent confirmed structure/liquidity low with an ATR buffer; the target is the nearest confirmed swing high above entry, or a conservative 2R projection when no overhead swing high is mapped. Only one confirmed entry per UTC day is allowed by the current safety guard. All short-side concepts are filters only: this is BTC/USD spot, with no shorting, margin or leverage.

Important methodology limits:
- Standard Binance.US klines provide candle OHLCV, not full volume-at-each-price data. The POC is therefore an approximation that distributes each candle's reported volume across its price range; it is not the TradingView fixed-range trade-level Volume Profile.
- Order blocks and demand zones are likewise mechanical candle-based approximations.
- This is a systematic translation of strategy concepts, not a verbatim reproduction of every video or evidence of a profitable edge. Backtesting with fees/slippage and forward validation are required before using material live capital.

## Production mode and safety gates

The production service is configured for `BOT_MODE=live`, `DRY_RUN=false`, and `LIVE_TRADING_ENABLED=true`. It will **not** submit orders until both `BINANCEUS_API_KEY` and `BINANCEUS_API_SECRET` are provided as Railway service secrets. When credentials are missing it stays online in setup-wait mode and the dashboard health endpoint remains available.

Use a Binance.US **system-generated HMAC Exchange API key** with Spot Trading enabled and **withdrawals disabled**. Do not put API keys in GitHub, source code, chat messages, or a public dashboard. Store them only in Railway Variables. Use IP restrictions where the deployment's outbound IP setup permits it.

Risk defaults (all configurable as Railway variables):

- BTC/USD spot only; no margin, leverage, shorts, transfers, or withdrawals.
- Maximum order: USD 15 (production variable; not a guaranteed order size).
- Maximum bot exposure: USD 20.
- Daily realized-loss stop: USD 5; the pause resets at the next UTC day boundary.
- Maximum estimated risk per trade: USD 0.50, further capped by the USD 15 order and USD 20 exposure limits.
- Intraday strategy: regime-adjusted SMA50, 4 independent confluence groups, 5-minute reversal, minimum 1:1.5 reward/risk, and at most one confirmed entry per UTC day.
- Live entry execution is separately gated by `LIVE_STRATEGY_ENABLED=true` and defaults to disabled. Do not enable until walk-forward backtest results have been reviewed.
- Optional external AI autonomy is gated by `AI_TRADE_GATE_ENABLED=true` and defaults to disabled. On each newly closed 5-minute candle, the model may choose BUY, HOLD, or SELL and may open a position even when the rules-based strategy says HOLD. It receives completed OHLCV candles from 1m, 5m, 15m, 1h, 4h, 1d, and 1w, heuristic summaries for doji/hammer/shooting-star/engulfing patterns, strategy diagnostics, current position context, fixed risk limits, and up to 20 recent completed-trade summaries. It does not receive chart images or every exchange interval. This is contextual use of stored outcomes, not model training or a guarantee of improved performance.
- AI autonomy cannot set order size, leverage, stop, target, or risk limits. The worker calculates an independent protective plan (recent 5m low minus 0.2 ATR, 2R target), enforces the existing order/exposure/daily-loss caps, and protects entries with Binance.US OCO orders. For an AI-requested early exit, it first cancels and confirms the OCO, reconciles any fills, and only then submits a market sell; uncertain outcomes remain pending for reconciliation and are never blindly retried. API errors, malformed replies, and decisions incompatible with the open-position state cause no new action.
- Enabling `AI_TRADE_GATE_ENABLED=true` makes AI the autonomous entry/exit decider even if `LIVE_STRATEGY_ENABLED=false`; the usual live-trading credential and safety gates still apply. Do not enable autonomous live entries before historical and forward testing.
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
- `MAX_ORDER_USD=15`
- `LIVE_STRATEGY_ENABLED=false` until historical validation is reviewed
- `MAX_EXPOSURE_USD=20`
- `MAX_DAILY_LOSS_USD=5`
- `MAX_RISK_PER_TRADE_USD=0.50`
- `POLL_SECONDS=30`
- `BINANCEUS_SYMBOL=BTCUSD`
- `DB_PATH=/data/live_daytrader.sqlite3`
- `AI_TRADE_GATE_ENABLED=false` (set true only after historical/forward testing and review of provider data handling)
- `AI_API_BASE_URL=https://api.openai.com/v1` (OpenAI-compatible Chat Completions endpoint)
- `AI_MODEL=gpt-4o-mini` (default; override for a different compatible provider/model)
- `AI_API_KEY=<provider key stored as a Railway secret>`
- `AI_API_TIMEOUT=20`

The REST client signs system-generated HMAC API keys using the percent-encoded request payload before HMAC-SHA256 (the Binance.US requirement introduced in the 2026 spot API upgrade). It checks the current exchangeInfo Spot/quoteOrderQty flags and permissionSets, reads account-specific MAX_ASSET filters through /api/v3/myFilters at startup, verifies account trading permission and market availability, and submits a non-executing test order before each live entry. The `canWithdraw` field returned by `/api/v3/account` is an account-level capability, not the API-key withdrawal scope; it is not used as a startup gate. This worker contains no withdrawal or transfer endpoint calls. Self-generated Ed25519/RSA API keys are not supported by this worker; use a system-generated HMAC Exchange API key. No first trade is guaranteed: the signal rules must be satisfied and the USD balance must meet the exchange minimum.

The AI trader expects an OpenAI-compatible `/chat/completions` API over HTTPS; the default URL targets OpenAI and the default model is `gpt-4o-mini`. Other compatible providers can be configured with their own base URL, model ID, and secret API key. Market candles, position details, and trade summaries are sent to that provider. The API key is separate from the Binance.US key. Never send either key in chat or commit it to the repository.

To verify the AI API credentials and response format without Binance credentials or any order submission, set `AI_API_BASE_URL`, `AI_MODEL`, and `AI_API_KEY`, then run:

```bash
python -m ai_trade_gate
```

The command makes one AI request with an empty test context and prints whether the response format was valid; it never submits a trade.

## Local verification

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python live_trader.py
```

Live trading is financially risky. Stops do not guarantee a fill at the stop price; market gaps, exchange outages, API restrictions, fees, liquidity and partial fills can cause losses. Monitor the service and exchange account.


## Historical validation (required before enabling live entries)

Run the public-data, no-credentials backtest locally:

```bash
python backtest_intraday.py --days 180 --fee 0.0002 --slippage-bps 5
```

The runner uses only candles closed at each simulated decision, enters on the next 5-minute open, limits to one entry per UTC day, models 0.02% fee per side by default, models 5 bps slippage per side, and assumes the stop fills first if stop and target are both touched in the same candle. It writes a JSON summary and CSV trade log. Fewer than 30 trades is explicitly flagged as weak evidence. Historical performance is not a guarantee; use walk-forward and out-of-sample periods before enabling live execution.


## BTC Brain AI integrado ao serviço Binance.US

O worker LIVE também lê candles horários fechados BTC/USD da Binance.US e calcula o módulo Pine Script **BTC Trend & Volume Clean Signals** (EMA 9/21/200, RSI 14 e volume SMA20 × 1,2). A avaliação é feita uma vez por candle horário fechado; o resultado é persistido em SQLite e exibido no painel autenticado como BUY, SELL ou HOLD.

**Esta integração é somente de análise e não envia ordens do BTC Brain.** Ela não altera a estratégia Neo Wilder existente nem as chaves de execução. O módulo BTC Brain não deve ser ligado a dinheiro real enquanto a validação independente continuar insuficiente: no primeiro teste de 5.000 candles, apenas 1 de 5 janelas Walk-Forward foi positiva e a janela holdout final não teve operações. O SELL é interpretado como sinal de saída spot, nunca abertura de posição vendida.
