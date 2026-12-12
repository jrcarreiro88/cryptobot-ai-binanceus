# Expanded BTC strategy discovery lab

## Purpose
Research only. This system generates and evaluates strategy hypotheses; it never submits orders and always returns `trade_authorized=false`.

## Candidate universe
The deterministic grid contains 2,240 unique candidates:
- 4 families: momentum, breakout, mean reversion and trend pullback;
- 8 lookbacks: 6, 9, 12, 18, 24, 36, 48 and 72 candles;
- 10 entry thresholds: 0.001 through 0.01;
- 7 holding horizons: 3, 6, 9, 12, 18, 24 and 36 candles.

Each candidate is evaluated with fee and slippage assumptions. Candle-gap-crossing observations are discarded. Train/validation screening uses chronological partitions and a 36-candle embargo. The broad lab inspects the untouched final test only once for the single validation-selected candidate.

## Walk-forward gate
The walk-forward workflow first pre-screens all 2,240 candidates using only the first 60% of the history. It then evaluates a configurable shortlist (default 100) across five chronological folds in the 60-80% period. The final 20% is held untouched and evaluated once for the single walk-forward winner. The report records the complete candidate count and the number receiving walk-forward evaluation.

## Interpretation and limitations
A large search creates multiple-testing and selection-bias risk. A positive backtest, validation fold, or holdout result is not proof of a durable edge. Any promising result requires independent replication on another period/source, realistic fees and slippage, parameter-stability checks, and live shadow forward testing before any separate human approval process. No research output grants live-trading authorization.
