# CryptoBot AI — Binance.US Spot

The service reads public Binance.US Spot market data and computes experimental candle signals. It has a guarded live-execution path, but paper mode is the default and live trading must remain disabled until private API authentication and the safety review pass.

## Safety configuration

- PAPER_TRADING=true by default.
- LIVE_TRADING=false by default.
- Live execution refuses to start if paper mode is also enabled.
- Every live BUY and SELL is hard-capped at USD 5 per order, with bot-owned BTC exposure capped at USD 25.
- A hard-coded 2% daily equity-drawdown circuit breaker is calculated from the persisted UTC start-of-day account equity and blocks new BUY entries once equity is down 2% or more. It does not guarantee a maximum loss, liquidate open positions, or protect against gaps, slippage, fees, outages, or exchange failures.
- An order whose final status cannot be confirmed is retained as pending and blocks further orders until manually reconciled against Binance.US.
- Withdrawals must remain disabled on the API key.

## Binance.US API key requirements

This CCXT integration expects a system-generated Exchange API key using HMAC, plus its matching secret. Binance.US documents system-generated and self-generated (RSA/Ed25519) key types; the current CCXT HMAC integration is configured for the system-generated key/secret pair. The system-generated API key is documented as 64 characters. Do not paste credentials into chat, source control, issue trackers, or logs.

In Binance.US API Management:
1. Create a new System generated Exchange API key.
2. Enable Read access and Spot Trading.
3. Keep withdrawals disabled.
4. If IP restrictions are used, allow Railway egress IPs only if they are known and stable.
5. Put the API key and secret directly into Railway service variables.

The startup check trims accidental leading/trailing whitespace and reports only the key length, never the key itself. Binance.US error -2014 means BAD_API_KEY_FMT; a -2015 response instead points to an invalid key, IP restriction, or permissions issue.

## Railway

Use the Dockerfile builder and mount a persistent volume at /data. The live order state is stored at /data/live_state.json; the paper ledger is stored separately at /data/state.json.

## Important limitations before live activation

- The strategy is experimental and has not been demonstrated profitable.
- The daily drawdown breaker is not a hard guaranteed loss cap.
- There is no per-position exchange-native stop-loss attached to each entry.
- Manual positions and balances not tracked by this bot are not fully reconciled into its equity calculation.
- An ambiguous or partially filled order requires manual reconciliation; the bot intentionally does not retry it automatically.

Do not enable LIVE_TRADING=true until the private API check succeeds and the remaining operational risks are reviewed.

## Candlestick research and analysis

See [CANDLESTICKS_REFERENCE.md](CANDLESTICKS_REFERENCE.md) for the expanded Portuguese reference. The candlestick_patterns module recognizes additional one- to five-candle formations for explanation only; these hits do not independently trigger live orders. Its synthetic unit tests are not a substitute for historical, out-of-sample BTC/USD validation.


## Isolated Turtle mode (Binance.US Spot)

The default STRATEGY_MODE=turtle routes the worker through turtle_trading.py only. It uses completed UTC daily candles plus the live BTC/USD ticker; the legacy 1m CCI/Bollinger/candlestick signals and the legacy 2% take-profit executor are not called in this mode. Turtle paper state is persisted separately at /data/turtle_state.json (override with TURTLE_STATE_PATH).

Implemented in the isolated paper engine:
- System 1: 20-day breakout, 10-day channel exit, skip after a profitable S1 trade, and a 55-day S1 failsafe breakout.
- System 2: 55-day breakout and 20-day channel exit.
- Original 20-day Wilder-smoothed True Range (N), initial 2N stop, 1%-of-equity N-based unit sizing, 0.5N add-on steps, and up to four units.
- Entry triggers require one exchange tick beyond the prior completed-day channel; a gap beyond the channel uses the current UTC daily open.\n- Market quantity, step size, tick size, min/max notional and account-specific MAX_ASSET validation helpers are covered by unit tests; runtime paper cycle reads the public market filters.\n- Paper commissions are estimated with TURTLE_FEE_RATE (default 0.1%).
- Existing hard paper limits remain USD 5 per order and USD 25 total exposure.

Safety boundary: STRATEGY_MODE=turtle refuses to start when LIVE_TRADING=true. This branch does not yet contain a dedicated integrated Turtle live-order executor or live exchange recovery loop, nor a multi-year out-of-sample backtest. The pending-order recovery module is currently a tested state-machine primitive only; it is not wired to order submission. Do not enable live trading or deploy this branch as a real-money strategy. STRATEGY_MODE=legacy retains the previous strategy and its existing behavior.
