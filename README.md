# CryptoBot AI — Binance.US BTC/USD

## Current branch status

This README describes the current `super-cerebro-integration` branch. The branch is a research/integration workspace. It has **not** been merged or deployed by this work.

There are three separate components; do not treat them as one connected live system:

1. **Production worker:** `main.py` starts `live_trader.py`. Its current production signal path is the 1-minute Pine Blue Midline strategy. It does not call the Neo Wilder research strategy.
2. **Neo Wilder research strategy:** `neo_wilder_strategy.py` is a deterministic, long-only spot research strategy using completed 5m, 15m and daily candles. It is not wired into the production worker.
3. **Historical PAPER replay:** `paper_backtest.py` replays the Neo Wilder strategy on public Binance.US history. It never authenticates to a trading account and never submits exchange orders. It is not a forward-running paper worker.

The private SUPER AGENTE IA service is a separate CodeWords service. Its multi-timeframe BTC analysis is read-only and is not yet connected to this repository's PAPER replay or production order path.

## Safety defaults

The Dockerfile on this branch now defaults to:

- `LIVE_TRADING_ENABLED=false`
- `LIVE_STRATEGY_ENABLED=false`
- `AI_TRADE_GATE_ENABLED=false`
- `DB_PATH=/data/paper_daytrader.sqlite3`

These are container defaults only. A Railway environment variable can override an image default; the actual Railway environment has not been inspected or changed here. Do not assume that a deployed service has these values until its environment is checked.

`live_trader.py` contains an AI decision helper, but the current worker loop does not call that helper. The loop currently fetches and evaluates the 1m Pine candles. The helper must not be described as active autonomous trading. The worker also requires `BOT_MODE=live`, `DRY_RUN=false`, `LIVE_TRADING_ENABLED=true`, valid Binance.US HMAC credentials, and the separate strategy gate before a real entry can be submitted.

No live order, exchange-account change, Railway deployment, PR merge or production environment change was performed as part of this research work.

## Neo Wilder strategy — research only

`neo_wilder_strategy.py` is a rules-based, long-only spot strategy. It evaluates completed candles and combines:

- Daily SMA50 as a risk-regime modifier, not an absolute intraday veto.
- Confirmed 15m swing structure and bullish break of structure.
- Liquidity-sweep candidates across recent completed 15m bars.
- OHLCV-derived POC and UTC-session VWAP estimates.
- Candle-based order-block/demand-zone estimates.
- A completed bullish 5m reversal and a minimum projected reward/risk of 1:1.5.

The 15m structure scan is bounded to the most recent 96 completed candles for predictable replay cost. POC and order-block values are approximations from OHLCV; they are not trade-at-price volume profile or institutional order-flow data.

The current strategy opens long spot positions only. It does not open shorts. Exit behavior in the historical replay is stop/target based, with any remaining position closed at the end of the replay window.

## Historical PAPER replay

`paper_backtest.py` downloads public Binance.US BTC/USD klines for 5m, 15m and 1d, removes the still-forming candle, and runs the Neo Wilder strategy with:

- Signal evaluated after a completed 5m candle.
- Entry at the next 5m candle open, with adverse slippage.
- Commission and slippage charged per side.
- Stop-first handling when stop and target are both touched in the same candle.
- Higher-timeframe candles admitted only after their close timestamp.
- Bounded rolling context for the strategy, with binary-search cutoffs for higher timeframes.
- Five chronological development windows and a separate final 20% holdout.
- Net P&L, profit factor, realized drawdown, fees and a weak-sample flag when fewer than 30 trades occur.

The default research capital is **USD 10,000**. This is a simulation baseline, not the user's available trading balance and not authorization to deploy that amount.

Run locally:

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python paper_backtest.py --days 180 --fee 0.0002 --slippage-bps 5 --initial-capital 10000 --position-fraction 0.95 --out paper-backtest-180d
python paper_backtest.py --days 365 --fee 0.0002 --slippage-bps 5 --initial-capital 10000 --position-fraction 0.95 --out paper-backtest-365d
```

The workflow `.github/workflows/multitimeframe-paper.yml` runs unit tests and the 180-day/365-day replay on relevant research changes. A green unit-test result is not evidence of a profitable strategy. The strategy still needs adequate trade count, net performance after costs, controlled drawdown, positive walk-forward periods, and a positive untouched holdout before any live consideration.

## Remaining integration work

1. Complete the 180-day and 365-day historical runs and inspect their JSON/CSV artifacts.
2. Evaluate whether 1h and 4h context should be added to the deterministic research strategy; the current Neo Wilder replay uses 5m/15m/1d.
3. Integrate the validated strategy into a separate forward-running PAPER worker. The legacy `daytrader.py` is not yet the new Neo Wilder paper worker.
4. Connect the read-only SUPER AGENTE IA analysis as a PAPER-only review overlay, with explicit logging and no order permissions.
5. Keep LIVE disabled until the full validation gate is met and the user explicitly approves a separate live activation.

## API key hygiene

Never commit Binance.US or AI-provider keys to Git, source files, logs or chat. Use system-generated Binance.US HMAC Exchange API credentials, enable only the required Spot permission, disable withdrawals, and store secrets only in the deployment secret manager. This repository contains no withdrawal or transfer workflow.

Trading can lose money. Fees, spread, slippage, market gaps, exchange outages, partial fills and API restrictions can materially change results. Backtests are simulations and do not guarantee future performance.
