"""Research-only multi-timeframe PAPER backtest for neo_wilder_strategy."""
from __future__ import annotations

from typing import Any, Callable


def run_backtest(
    candles_5m: list[list[Any]],
    candles_15m: list[list[Any]],
    candles_1d: list[list[Any]],
    *,
    fee_rate: float = 0.0002,
    slippage: float = 0.0005,
    initial_capital: float = 1000.0,
    position_fraction: float = 0.95,
    analyzer: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Replay closed candles with next-bar fills and long-only spot accounting."""
    raise NotImplementedError("Multi-timeframe PAPER replay is not implemented yet.")
