# BTC chart-analysis brain

The `chart_analysis_brain.py` module is a read-only, explainable OHLCV analysis layer.

## Inputs
- A mapping of timeframe names (for example `5m`, `15m`, `1h`, `4h`, `1d`) to completed Binance-style candles: `[timestamp_ms, open, high, low, close, volume]`.
- At least 60 candles per timeframe.
- Timestamps must be strictly increasing; OHLCV values must be valid.

## Outputs
Per timeframe: EMA 20/50/200, RSI(14), MACD(12,26,9), Bollinger Bands(20,2), ATR(14), ADX(14), volume ratio, UTC-session VWAP, confirmed swing pivots, clustered support/resistance estimates, Fibonacci retracements, and the latest candle patterns.

Across timeframes: trend alignment, momentum and a transparent evidence score. The score is not a probability and the output is not an order instruction.

## Data limitations
- Support/resistance and Fibonacci levels are mechanical OHLCV estimates.
- VWAP is calculated only from the candles supplied for the latest UTC date.
- Candle-based patterns and pivot points are descriptive and may repaint until the right-side confirmation candles have closed.
- OHLCV volume-profile estimates are not exchange trade-at-price data; this module does not claim to observe order-book depth, institutional flow, or actual liquidity.
- Only completed candles should be passed. Missing timestamps should be handled as gaps by upstream data-quality checks.

## Safety boundary
`trade_authorized` is always false. The chart report is attached to strategy diagnostics for observability only; it does not change live-trading gates, position sizing, entry thresholds, or order execution.


Research workflow validation also purges ML labels and simulated trades whose lookback/holding windows intersect a missing 5-minute interval. The complete 365-day training and 90-day strategy tournament must pass before this research branch is considered validated.
