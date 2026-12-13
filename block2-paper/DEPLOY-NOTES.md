# Block 2 PAPER service payload

This directory is the isolated deployment root for `CryptoBot AI - Block2 Paper`.

The Dockerfile reconstructs the application source from the ordered text chunks in `.payload/part-*.b64`, installs the pinned dependencies, runs the full offline unittest suite, then starts FastAPI with one Uvicorn worker.

The reconstructed app is extracted to `/app` in the container. Its durable database path is supplied by Railway as `DATABASE_PATH=/data/bot.sqlite3`; Railway must mount the dedicated Block 2 volume at `/data`.

Safe deployment settings:
- `PAPER_TRADING=true`
- `LIVE_TRADING_ENABLED=false`
- no order-submission route is used by the diagnostic; it calls only Binance.US `POST /api/v3/order/test`.

Do not connect this directory to the LIVE service. Do not put Binance.US credentials in Git. Add a dedicated diagnostic API key as service-only Railway variables:
- `BINANCE_US_API_KEY` and `BINANCE_US_SECRET_KEY`, or the accepted aliases `BINANCE_API_KEY` and `BINANCE_API_SECRET`.

The diagnostic reports whether signed checks were skipped when keys are not configured. The API key must have reading access for `/api/v3/myFilters` and Spot Trading permission for the non-executing order-test endpoint. No withdrawals are required.
