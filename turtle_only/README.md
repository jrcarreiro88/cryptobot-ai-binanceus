# Turtle-only Binance.US worker

This is a separate deployable service, not a mode switch inside the legacy bot.
Build using the repository root as the build context and `turtle_only/Dockerfile`
as the Dockerfile path. Mount a persistent volume at `/data`.

## Isolation

- Entrypoint: `turtle_only/main.py`
- Strategy: `turtle_trading.py` only
- Execution helpers: `turtle_exchange_filters.py`, `turtle_order_recovery.py`,
  and `turtle_live_execution.py`
- State files use the `/data/turtle_only_*` namespace.
- No imports from `bot.py`, `live_execution.py`, dashboard, or legacy indicators.
- Do not deploy this service over the legacy Railway service.

## Current release gate

The dedicated worker starts in paper mode. Real-money mode is deliberately
fail-closed until the strategy cycle is integrated with actual exchange balances,
fill/fee reconciliation, and exchange-side protective orders, and the complete
restart/recovery test suite passes. Setting `TURTLE_LIVE_TRADING=true` currently
causes startup to stop; it does not submit an order.

## Binance.US

Use a dedicated API key with read and Spot-trading permissions only; withdrawals
must remain disabled. Store credentials in the new Turtle service's secret
environment variables, never in source control or chat.
