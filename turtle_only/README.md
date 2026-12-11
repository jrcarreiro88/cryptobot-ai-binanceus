# BTC 1M Pro Binance.US worker

This is a separate deployable service. Build using the repository root as the
build context and `turtle_only/Dockerfile` as the Dockerfile path. Mount a
persistent volume at `/data`.

## Current strategy

- Entrypoint: `turtle_only/main.py`
- Strategy: `btc_1m_strategy.py`
- Paper execution and ledger: `btc_1m_worker.py`
- Market/account filter helpers: `turtle_exchange_filters.py`
- The signal engine evaluates completed 1-minute BTC/USD candles only.
- Combined signal engine preserves the repository's CCI(14)/SMA(3) + Bollinger(20) entry/exit paths and the BTC 1M Pro confirmation path.
- Bollinger deviation defaults to 2.6 (`BB_MULT`, safely clamped to 2.0–3.0) to keep more 1m opportunities; 3.0 is stricter and produces fewer signals.
- BTC 1M Pro uses EMA 9/21/200, UTC-day VWAP, DMI/ADX(14,14), ATR(14) versus its 20-period SMA, volume versus SMA20 × 1.2, candle body/range > 0.55, and RSI(9).
- CCI/Bollinger BUY paths: CCI average <= -60 with lower-band touch; confirmed CCI/price recovery from oversold; continuation when EMA9>EMA21, close>EMA9/VWAP20, RSI14 50–72, volume >=1.05x and price rising; or BTC 1M Pro BUY.
- SELL/exit paths: CCI average >= +100, upper Bollinger touch, or BTC 1M Pro SELL. No short positions are opened.
- VWAP uses the complete current UTC day; the worker pages through the Binance.US
  1-minute candle endpoint to avoid calculating VWAP from a partial day.

## Paper risk limits

- Starting paper ledger: at most USD 25.
- Maximum paper entry: USD 5.
- Maximum paper exposure: USD 25.
- Daily paper loss breaker: USD 10.
- Paper fee estimate defaults to 0.1% and can be configured with
  `TURTLE_FEE_RATE`. It is not a claim about the user's actual exchange rate.
- Paper exits occur on the confirmed SELL signal or a 2% net take-profit target after modeled entry and exit fees (configurable with `BTC_1M_NET_TAKE_PROFIT`).
- Paper orders are simulated from confirmed candle closes and persisted to
  `/data/btc_1m_pro_paper.json`.

## Live release gate

The production entrypoint remains fail-closed for LIVE. This strategy module and
paper ledger do not place real orders. LIVE must not be enabled until startup
balance ownership/reconciliation, exact per-trade fee accounting (including
non-USD fee assets), order idempotency/recovery, and exchange-side protective
orders are integrated and independently tested. The existing isolated executor
is not connected to this worker and must not be treated as a live trading bot.

Use a dedicated Binance.US API key with read and Spot-trading permissions only;
withdrawals must remain disabled. Store credentials in Railway secret variables,
never in source control or chat.
