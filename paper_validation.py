"""Chronological walk-forward and frozen-holdout evaluation for PAPER rules.

This module does not fit or optimize parameters. It evaluates the supplied
fixed rule engines on sequential out-of-sample windows and a final holdout.
Each segment starts with a fresh PAPER portfolio and uses preceding candles
only as indicator warmup.
"""
from __future__ import annotations

from typing import Any

from paper_backtest import _valid_1m, run_historical_paper_backtest


def run_walk_forward_paper_validation(
    candles_1m: list[dict[str, Any]],
    *,
    initial_usd: float = 100.0,
    initial_btc: float = 0.0,
    buy_quote_usd: float = 20.0,
    fee_rate: float = 0.0002,
    slippage_rate: float = 0.0005,
    warmup_bars: int = 450,
    out_of_sample_bars: int = 43_200,
    holdout_bars: int = 43_200,
) -> dict[str, Any]:
    """Evaluate fixed rules on sequential OOS windows plus a final untouched holdout."""
    if not _valid_1m(candles_1m):
        return {"status": "REJECTED", "reason": "invalid_or_nonchronological_1m_data"}
    integer_config = (warmup_bars, out_of_sample_bars, holdout_bars)
    if any(isinstance(x, bool) or not isinstance(x, int) for x in integer_config):
        return {"status": "REJECTED", "reason": "invalid_window_configuration"}
    if warmup_bars < 450 or out_of_sample_bars < 1 or holdout_bars < 1:
        return {"status": "REJECTED", "reason": "invalid_window_configuration"}
    if len(candles_1m) < warmup_bars + out_of_sample_bars + holdout_bars:
        return {"status": "REJECTED", "reason": "insufficient_history_for_warmup_oos_and_holdout"}

    holdout_start = len(candles_1m) - holdout_bars
    windows = []
    cursor = warmup_bars
    while cursor + out_of_sample_bars <= holdout_start:
        start = cursor
        end = start + out_of_sample_bars
        segment = candles_1m[start - warmup_bars:end]
        result = run_historical_paper_backtest(
            segment,
            initial_usd=initial_usd,
            initial_btc=initial_btc,
            buy_quote_usd=buy_quote_usd,
            fee_rate=fee_rate,
            slippage_rate=slippage_rate,
            trade_start_timestamp=candles_1m[start]["timestamp"],
        )
        if result.get("status") != "COMPLETED":
            return {"status": "REJECTED", "reason": "walk_forward_window_failed",
                    "window_index": len(windows), "detail": result}
        windows.append({
            "window": len(windows) + 1,
            "warmup_start_timestamp": segment[0]["timestamp"],
            "oos_start_timestamp": candles_1m[start]["timestamp"],
            "oos_end_timestamp": candles_1m[end - 1]["timestamp"],
            "bars": out_of_sample_bars,
            "result": result,
        })
        cursor = end

    holdout_segment = candles_1m[holdout_start - warmup_bars:]
    holdout = run_historical_paper_backtest(
        holdout_segment,
        initial_usd=initial_usd,
        initial_btc=initial_btc,
        buy_quote_usd=buy_quote_usd,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
        trade_start_timestamp=candles_1m[holdout_start]["timestamp"],
    )
    if holdout.get("status") != "COMPLETED":
        return {"status": "REJECTED", "reason": "frozen_holdout_failed", "detail": holdout}

    return {
        "status": "COMPLETED",
        "mode": "PAPER_WALK_FORWARD_AND_FROZEN_HOLDOUT",
        "parameter_fitting_performed": False,
        "walk_forward_window_count": len(windows),
        "walk_forward_windows": windows,
        "frozen_holdout": {
            "start_timestamp": candles_1m[holdout_start]["timestamp"],
            "end_timestamp": candles_1m[-1]["timestamp"],
            "bars": holdout_bars,
            "result": holdout,
        },
        "limitations": [
            "The rule engines are fixed; this is evaluation, not model training or parameter optimization.",
            "Each out-of-sample window and the final holdout starts with a fresh PAPER portfolio.",
            "The holdout is evaluated once by this function; do not tune rules after inspecting it.",
            "Historical performance does not guarantee future results.",
        ],
    }
