# CryptoBot AI — Binance.US

This repository contains the existing CryptoBot application and a separate Turtle BTC AI worker for Binance.US Spot (long-only).

## Turtle BTC AI

Run the dedicated worker with `python turtle_bot.py`. It implements:
- System 1 entry: breakout above the previous 20 completed daily highs.
- System 2 entry: breakout above the previous 55 completed daily highs (used when the next S1 breakout is skipped).
- System 1 exit: close below the previous 10 completed daily lows.
- System 2 exit: close below the previous 20 completed daily lows.
- Volatility unit N: 20-day average true range.
- Initial protective stop: 2N per entry lot.
- Pyramiding: add one unit each 0.5N in favor, up to four units per campaign.
- Long-only spot execution; it never opens short positions.

The strategy evaluates the live ticker against channels calculated from completed UTC daily candles. It polls every 30 seconds by default.

## Safety defaults and important limitations

- `DRY_RUN=true` by default. No real orders are sent until live mode is deliberately enabled.
- Default per-order notional cap: USD 5. Default total bot-owned position cap: USD 25.
- Unit risk budget defaults to 1% of estimated account equity, clipped by the hard caps and free USD.
- Only BTC bought and recorded by this worker is eligible for sale; existing BTC in the account is not treated as bot inventory.
- State is stored in SQLite at `/data/turtle.sqlite3`; Railway must mount a persistent volume at `/data`.
- Live mode refuses to initialize a missing state database unless `ALLOW_EMPTY_STATE=true` is deliberately set for the first boot.
- The worker writes a pending-order intent before sending a live order. If the process stops before the resulting fill is reconciled to state, the worker halts on restart rather than risk duplicate orders.
- The 2N stop and channel exits are monitored by the worker, not guaranteed exchange-hosted stop orders. If the process, host, network or exchange is unavailable, an exit may not execute at its intended price. Gaps and slippage are possible; 24/7 hosting is not a guarantee.
- The S1 skip filter uses gross campaign PnL; exchange fees are not yet included in the win/loss classification.

## Configuration

Copy `.env.example` and set environment variables in your deployment environment. Never commit API credentials.

| Variable | Default | Meaning |
|---|---:|---|
| `DRY_RUN` | `true` | Safe mode; no real orders |
| `SYMBOL` | `BTC/USD` | Binance.US spot market; must be available in your account/region |
| `POLL_SECONDS` | `30` | Price/stop monitoring interval |
| `RISK_PER_UNIT` | `0.01` | Risk budget per unit |
| `MAX_ORDER_USD` | `5` | Maximum notional per unit |
| `MAX_POSITION_USD` | `25` | Maximum bot-owned BTC notional |
| `MAX_UNITS` | `4` | Maximum campaign units |
| `DB_PATH` | `/data/turtle.sqlite3` | Persistent state path |
| `BINANCEUS_API_KEY` | empty | Secret; set only in Railway variables |
| `BINANCEUS_API_SECRET` | empty | Secret; set only in Railway variables |
| `ALLOW_EMPTY_STATE` | `false` | One-time first live database bootstrap only |

For live trading, use a dedicated Binance.US API key with only required Spot permissions, disable withdrawals, and restrict IP access where supported. Never paste API keys into chat or commit them to GitHub.

## Test

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

## Railway deployment

The repository includes a Dockerfile and Railway configuration for the Turtle worker. The existing Railway project was inspected and currently has no services configured. A GitHub code commit does not deploy or start a worker by itself. Before deployment, create a worker service from this repository and attach a persistent volume mounted at `/data`. Keep `DRY_RUN=true` during initial validation. Do not switch to live trading until exchange market availability, API permissions, fees, order minimums, persistent storage and order reconciliation have been verified.

No profitability, fill-price, or uninterrupted-uptime guarantee is made.
