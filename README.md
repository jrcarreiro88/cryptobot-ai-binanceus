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


## Latest empirical validation — 2026-12-17

GitHub Actions run `49999370239` completed successfully on commit `b55766080aad3053a77d04d4e69d218980c2aebe`. The workflow compiled the Python modules, passed unit tests, completed both historical replays, and uploaded the artifact `multi-timeframe-paper-validation`.

The reports use public Binance.US BTCUSD candles, 2 bps commission per side, 5 bps adverse slippage per side, and 95% of simulated equity per position. Starting equity is USD 10,000. These are research assumptions, not a user's available balance.

| Metric | 180-day replay | 365-day replay |
|---|---:|---:|
| Closed trades | 30 | 53 |
| Win rate | 26.67% | 24.53% |
| Net P&L | -USD 1,022.43 | -USD 2,377.05 |
| Return | -10.22% | -23.77% |
| Profit factor | 0.609 | 0.404 |
| Realized max drawdown | 14.88% | 23.77% |
| Fees | USD 114.37 | USD 178.02 |
| Positive development windows | 1/5 | 1/5 |

The separate final holdout was also negative and weak-sample sized: 1 trade / -USD 435.17 / PF 0.0 in the 180-day run; 8 trades / -USD 732.15 / PF 0.220 in the 365-day run. Every walk-forward development window was also flagged weak-sample (fewer than 30 trades per window). Do not interpret the successful workflow as a successful strategy.

Trade-log diagnostics:

- 365-day exits: 34 STOP, 6 STOP_GAP, 12 TARGET, 1 TARGET_GAP.
- 180-day exits: 17 STOP, 5 STOP_GAP, 8 TARGET.
- 51 of 53 trades in the 365-day report used `SWEEP_VALUE_RECLAIM`; only 2 used `BOS_PULLBACK`.
- 365-day gross P&L was -USD 2,199.03 before USD 178.02 of fees. Costs worsen the result but do not explain the underlying negative expectancy.
- Important report-version caveat: this artifact was produced from commit b55766080aad3053a77d04d4e69d218980c2aebe, whose drawdown calculation used realized closed-trade equity only. The current branch version of `paper_backtest.py` now includes adverse intrabar mark-to-market drawdown and `tests/test_paper_backtest.py` includes a regression test for it. The 14.88% / 23.77% drawdown figures above are therefore from the older calculation and must not be treated as the updated risk figures. A fresh 180-day/365-day run is required to publish current drawdown metrics. Net P&L, trade counts, win rates and profit factors above remain the results from the completed historical run.

**Decision: FAIL — keep the Neo Wilder strategy research-only; do not connect it to live order execution.** The current evidence does not meet PF > 1, positive holdout, adequate sample size, or walk-forward consistency requirements.

Next research iteration must be a pre-registered, isolated ablation study rather than a parameter sweep against the same holdout:

1. Diagnose `SWEEP_VALUE_RECLAIM` independently from `BOS_PULLBACK`; report trade count, gross/net expectancy, stop/target distribution, and drawdown by setup.
2. Audit stop distance and reward/risk at entry, including gap exits and the same-candle stop-first assumption.
3. Re-run both periods with the current intratrade mark-to-market drawdown implementation; then add exposure reporting.
4. Change one hypothesis at a time on development data only; freeze a fresh holdout before any retest.
5. Require materially more than 30 trades in each evaluation segment before drawing conclusions.

No live activation, production deployment, PR merge, or order submission was performed.


### Setup-level diagnostic from the archived trade logs

The archived trade CSVs were grouped by `setup_type` and `exit_reason` to isolate the dominant source of losses:

| Setup / metric | 180-day replay | 365-day replay |
|---|---:|---:|
| `SWEEP_VALUE_RECLAIM` trades | 29 | 51 |
| `SWEEP_VALUE_RECLAIM` wins | 8 (27.6%) | 13 (25.5%) |
| `SWEEP_VALUE_RECLAIM` net P&L | -USD 812.69 | -USD 2,116.05 |
| `BOS_PULLBACK` trades | 1 | 2 |
| `BOS_PULLBACK` net P&L | -USD 209.74 | -USD 261.00 |
| Average planned stop distance | 1.14% | 1.03% |
| Average planned target distance | 2.17% | 1.97% |

In the 365-day sample, `SWEEP_VALUE_RECLAIM` had 13 winners and 38 losing exits; its realized average winner was about USD 124.15 versus an average loss of about USD 98.16. The win rate (25.5%) is below the approximate pre-cost break-even rate implied by the average planned reward/risk (~34%). The 180-day setup had a 27.6% win rate, also below its approximate pre-cost break-even level.

All 12 `TARGET` exits in the 365-day sample were winners, while all 34 `STOP` and all 6 `STOP_GAP` exits were losses. This indicates that the current issue is not simply commissions: the entry setup is not reaching its target often enough, and gap losses further damage expectancy.

These setup diagnostics come from the archived run on `b557660...`; its reported drawdown excludes intratrade mark-to-market. The newer drawdown implementation must be validated by a fresh complete run before those risk figures are used.

**Research decision:** do not tune against the archived final holdout. On development data only, test one pre-registered hypothesis at a time: improve the quality/timing of `SWEEP_VALUE_RECLAIM`, separately evaluate the sparse `BOS_PULLBACK` setup, and report stop-gap behavior. Freeze a new untouched holdout before any final evaluation.

## Continuous PAPER runner — research only

A separate public-data PAPER process is available:

```powershell
py -m pip install -r requirements.txt
py paper_daemon.py --db-path .\\paper_engine.sqlite3 --initial-equity 10000 --fee-rate 0.0002 --slippage 0.0005 --position-fraction 0.95 --poll-seconds 15
```

- Uses only public `GET /api/v3/klines` market data from Binance.US for BTCUSD; no API key or account permission is required.
- Processes completed 5m candles only. The engine independently excludes 15m and daily candles whose scheduled close is later than the 5m decision cutoff, preventing higher-timeframe look-ahead.
- BUY decisions are queued and simulated at the next 5m candle open. Simulated entries/exits include adverse slippage and per-side fees.
- Existing positions are managed by the candle-confirmed Profit Runner and conservative stop/target handling; if a candle touches both stop and target, stop is assumed first.
- SQLite persists simulated equity, pending entries, open position, runner state, decisions and closed trades. Reprocessing the same or an older 5m candle is a no-op.
- The default USD 10,000 is simulated starting equity only. It is not a Binance.US balance or a recommendation to allocate that amount.
- Stop the process with Ctrl+C. The runner is not wired into `main.py`, `Procfile`, `Dockerfile`, or Railway; it must be started separately and cannot submit exchange orders.

Focused isolated verification on the current branch passed 9 tests covering public closed-candle filtering, next-bar entry fills, restart persistence, idempotency, simulated exits/fees, and higher-timeframe look-ahead exclusion. GitHub Actions still provides the repository-level verification gate.


### Fresh validation evidence (2026-12-17)

The GitHub Actions run for commit `4f9f052` completed successfully: Python compile/unit tests, BTC Day Trader tests, and the multi-timeframe PAPER workflow (including the 180-day and 365-day historical replays). The downloaded reports show:

| Neo Wilder replay | 180 days | 365 days |
|---|---:|---:|
| Trades | 30 | 53 |
| Win rate | 26.7% | 24.5% |
| Net P&L | -USD 1,022.43 | -USD 2,377.05 |
| Profit factor | 0.609 | 0.404 |
| Maximum drawdown | 16.34% | 24.68% |
| Fees | USD 114.37 | USD 178.02 |
| Positive walk-forward windows | 1/5 | 1/5 |

All five walk-forward windows in each period had fewer than 30 trades, so the segment-level evidence is weak. The best-looking individual window is not sufficient to approve the strategy. The overall 365-day loss and drawdown fail the project's acceptance criteria.

The separate legacy 1m strategy replay was substantially worse: net -USD 18.91 from USD 20 over 180 days (PF 0.004), and net -USD 19.87 over 365 days (PF 0.008). It remains rejected.

A public-data smoke test on 2026-12-17 fetched Binance.US BTCUSD 5m/15m/1d candles and processed one cycle without credentials or order access. The engine returned HOLD: daily regime SHORT, 1/4 independent confluence groups, no position, no pending entry, and no trade. This is a one-cycle integration check, not a live-performance or long-duration PAPER certification.

The PAPER engine now also cancels a queued entry if the next candle opens outside the planned stop/target interval after slippage, and it closes SQLite connections after each operation. Focused isolated tests currently cover 11 engine/daemon cases. The multi-timeframe workflow path filters include the engine, daemon, and their tests so future edits trigger the longer validation workflow.
