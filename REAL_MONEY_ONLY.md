# CryptoBot AI — Real Money Only

This branch removes the paper-trading execution path. It is restricted to Binance.US Spot BTC/USD.

## Required Railway environment
- LIVE_TRADING=true
- PAPER_TRADING=false
- EXCHANGE_ID=binanceus
- SYMBOLS=BTC/USD
- MAX_POSITION_USD=5
- MAX_TOTAL_EXPOSURE_USD=25
- DAILY_LOSS_LIMIT_USD=10
- BINANCE_API_KEY and BINANCE_API_SECRET: system-generated Exchange API credentials entered directly in Railway; never paste them into chat or source control.
- API key permissions: Read + Spot Trading; withdrawals disabled.
- If IP restrictions are enabled, allowlist every Railway static outbound IPv4 address for the service region.

## Fail-closed behavior
The worker refuses to start its trading loop unless LIVE_TRADING is explicitly true, PAPER_TRADING is false, the exchange is Binance.US, and the sole symbol is BTC/USD. Private account authentication and a non-executing /api/v3/order/test request must pass before trade execution is unlocked.

The permission test sends a small BUY LIMIT test request below the USD 5 cap to Binance.US's test endpoint only. It never submits an executable order. This checks credentials and TRADE permission, not available funds or future fills.

Hard-coded live risk limits: USD 5/order, USD 25 aggregate BTC exposure, and USD 10 daily loss. The bot will not sell BTC that it did not acquire and track itself.

## Release gate
Do not deploy or enable this branch until a fresh system-generated key has been created after revoking any previously exposed key, Railway outbound IP addresses have been allowlisted at Binance.US, and automated tests pass. The first live order still requires the user's explicit confirmation after the non-executing authorization checks pass.
