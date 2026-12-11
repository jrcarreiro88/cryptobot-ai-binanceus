# CryptoBot AI — Binance.US

This repository contains the existing CryptoBot application and a separate Turtle BTC worker for Binance.US Spot (long-only).

## Turtle BTC worker

Run the dedicated worker with \`python turtle_bot.py\`. The worker evaluates completed UTC daily candles and the live BTC/USD ticker. It implements:

- System 1: enter on a 20-day high breakout; exit on the 10-day low channel.
- System 1 skip filter: evaluate the prior 20-day breakout whether it was traded or skipped, and regardless of whether it was an upside or downside breakout. A breakout is a winner only when its profitable 10-day exit occurs before price moves 2N against the hypothetical entry. A skipped breakout is still tracked and becomes the reference for the next signal. Downside breakouts are simulated for this filter only; the spot worker never shorts.
- System 2 failsafe: when System 1 is skipped, a 55-day high breakout remains eligible; the 55-day signal is not rejected by the prior System 1 result.
- N: 20-day Wilder-smoothed Average True Range, including gaps.
- Unit sizing: one N adverse move is budgeted at 1% of estimated equity; initial stop is 2N.
- Pyramiding: add at 0.5N intervals from the prior fill, up to four units; after an add, the campaign stop is moved to 2N below the latest fill.
- Long-only spot execution. It does not open short positions.

The worker checks the ticker every 30 seconds by default. Channel levels use the preceding completed daily candles and entries require price to trade at least one exchange tick beyond the channel. System 1 virtual outcomes are rebuilt from up to 1,000 daily candles on first-run migration and then persisted in SQLite.

## Safety defaults and limitations

- \`DRY_RUN=true\` by default. In this mode the worker never calls the exchange order-creation API.
- Paper funds are a persistent virtual wallet: starting balance USD 1,000, BTC inventory tracked separately, and estimated fees debited/credited on simulated fills using \`FEE_BUFFER\`.
- Default per-order notional cap: USD 5. Default total bot-owned position cap: USD 25.
- Unit risk budget defaults to 1% of estimated equity, clipped by hard caps and available virtual/live USD.
- Only BTC recorded as purchased by this worker is eligible for sale; unrelated BTC in the exchange account is not treated as bot inventory.
- State is stored in SQLite at \`/data/turtle.sqlite3\`; Railway must mount a persistent volume at \`/data\`.
- Live mode refuses to initialize a missing or empty state database unless \`ALLOW_EMPTY_STATE=true\` is deliberately set for the first boot.
- The worker writes a pending-order intent before sending a live order. If the process stops before the resulting fill is reconciled, it halts on restart rather than risk duplicate orders.
- The 2N stop and channel exits are monitored by the worker, not guaranteed exchange-hosted stop orders. If the worker, host, network or exchange is unavailable, an exit may not execute at its intended price. Gaps and slippage are possible; uninterrupted 24/7 uptime is not guaranteed.
- If a daily candle touches both the 2N adverse level and the 10-day exit, the S1 historical filter classifies it conservatively as a loser because OHLC data does not reveal which level traded first.
- This is a single-campaign, long-only spot adaptation. It does not reproduce the original multi-market futures portfolio, short trades, notional-account drawdown adjustments or simultaneous independent S1/S2 portfolios.

## Configuration

| Variable | Default | Meaning |
|---|---:|---|
| \`DRY_RUN\` | \`true\` | Safe mode; no real orders |
| \`SYMBOL\` | \`BTC/USD\` | Binance.US spot market; must be available in the account/region |
| \`POLL_SECONDS\` | \`30\` | Price/stop monitoring interval; minimum 5 seconds |
| \`RISK_PER_UNIT\` | \`0.01\` | Risk budget per unit; maximum 1% |
| \`MAX_ORDER_USD\` | \`5\` | Maximum notional per order |
| \`MAX_POSITION_USD\` | \`25\` | Maximum bot-owned BTC notional |
| \`MAX_UNITS\` | \`4\` | Maximum campaign units |
| \`FEE_BUFFER\` | \`0.003\` | Estimated fee reserve for paper-wallet accounting and order sizing |
| \`DB_PATH\` | \`/data/turtle.sqlite3\` | Persistent state path |
| \`BINANCEUS_API_KEY\` | empty | Secret; set only in Railway variables |
| \`BINANCEUS_API_SECRET\` | empty | Secret; set only in Railway variables |
| \`ALLOW_EMPTY_STATE\` | \`false\` | First live database bootstrap only |

Boolean environment variables must be explicitly \`true/false\`, \`1/0\`, \`yes/no\` or \`on/off\`; invalid values fail startup rather than silently changing execution mode.

For any future live trading, use a dedicated Binance.US API key with only required Spot permissions, disable withdrawals, and restrict IP access where supported. Never paste API keys into chat or commit them to GitHub.

## Tests

\`\`\`bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
\`\`\`

The tests cover channel and N calculations, the historical System 1 filter, the 2N/10-day outcome ordering, state persistence, strict dry-run parsing, paper-wallet accounting, and the hard guarantee that simulated buy/sell calls never invoke \`create_order\`.

## Railway deployment

Deploy the dedicated worker from this repository and attach a persistent volume mounted at \`/data\`. Keep \`DRY_RUN=true\` during initial validation. Do not switch to live trading until exchange market availability, API permissions, fees, order minimums, persistent storage and order reconciliation have been independently verified.

No profitability, fill-price, or uninterrupted-uptime guarantee is made.
