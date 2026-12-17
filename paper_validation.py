"""Calendar-based walk-forward and frozen-holdout evaluation for PAPER rules."""
from __future__ import annotations
from bisect import bisect_left
from typing import Any
from paper_backtest import _valid_1m, run_historical_paper_backtest
from paper_metrics import realized_fifo_metrics
from paper_scorecard import evaluate_paper_scorecard

MINUTE_MS = 60_000
DAY_MS = 24 * 60 * MINUTE_MS

def _attach_closed_lot_metrics(result: dict[str, Any], initial_btc: float,
                               initial_btc_cost_basis_usd: float | None = None) -> None:
    ledger = result.get("ledger")
    if not isinstance(ledger, list):
        result["realized_metrics_status"] = "UNAVAILABLE"
        result["realized_metrics_reason"] = "paper_ledger_missing"
        result["closed_entry_lot_count"] = None
        result["closed_entry_lot_net_pnl_usd"] = None
        result["closed_entry_lot_profit_factor"] = None
        result["closed_entry_lot_winning_count"] = None
        result["closed_entry_lot_losing_count"] = None
        return
    metrics = realized_fifo_metrics(ledger, initial_btc=initial_btc,
                                     initial_btc_cost_basis_usd=initial_btc_cost_basis_usd)
    result["realized_metrics_status"] = metrics.get("status")
    result["realized_metrics_reason"] = metrics.get("reason")
    result["closed_entry_lot_count"] = metrics.get("closed_entry_lot_count")
    result["closed_entry_lot_net_pnl_usd"] = metrics.get("closed_entry_lot_net_pnl_usd")
    result["closed_entry_lot_profit_factor"] = metrics.get("closed_entry_lot_profit_factor")
    result["closed_entry_lot_winning_count"] = metrics.get("closed_entry_lot_winning_count")
    result["closed_entry_lot_losing_count"] = metrics.get("closed_entry_lot_losing_count")
    if metrics.get("status") != "OK":
        result["realized_metrics_status"] = metrics.get("status")
        result["realized_metrics_reason"] = metrics.get("reason")

def run_walk_forward_paper_validation(
    candles_1m: list[dict[str, Any]], *, initial_usd: float = 100.0,
    initial_btc: float = 0.0, initial_btc_cost_basis_usd: float | None = None,
    buy_quote_usd: float = 20.0,
    fee_rate: float = 0.0002, slippage_rate: float = 0.0005,
    warmup_bars: int = 450, out_of_sample_days: int = 30,
    holdout_days: int = 30,
) -> dict[str, Any]:
    """Evaluate fixed rules on sequential calendar OOS windows and final holdout."""
    if not _valid_1m(candles_1m):
        return {"status": "REJECTED", "reason": "invalid_or_nonchronological_1m_data"}
    config = (warmup_bars, out_of_sample_days, holdout_days)
    if any(isinstance(v, bool) or not isinstance(v, int) for v in config) or warmup_bars < 450 or out_of_sample_days < 1 or holdout_days < 1:
        return {"status": "REJECTED", "reason": "invalid_window_configuration"}
    timestamps = [row["timestamp"] for row in candles_1m]
    holdout_duration_ms = holdout_days * DAY_MS
    oos_duration_ms = out_of_sample_days * DAY_MS
    holdout_start_timestamp = timestamps[-1] - holdout_duration_ms + MINUTE_MS
    holdout_start_index = bisect_left(timestamps, holdout_start_timestamp)
    first_oos_index = warmup_bars
    if holdout_start_index - first_oos_index < 1 or first_oos_index >= len(candles_1m):
        return {"status": "REJECTED", "reason": "insufficient_history_for_warmup_oos_and_holdout"}
    windows = []
    cursor_timestamp = timestamps[first_oos_index]
    while cursor_timestamp + oos_duration_ms <= holdout_start_timestamp:
        start_index = bisect_left(timestamps, cursor_timestamp)
        end_timestamp = cursor_timestamp + oos_duration_ms
        end_index = bisect_left(timestamps, end_timestamp)
        warmup_start_index = start_index - warmup_bars
        if warmup_start_index < 0 or end_index <= start_index:
            return {"status": "REJECTED", "reason": "insufficient_history_for_warmup_oos_and_holdout"}
        segment = candles_1m[warmup_start_index:end_index]
        result = run_historical_paper_backtest(segment, initial_usd=initial_usd,
            initial_btc=initial_btc, buy_quote_usd=buy_quote_usd, fee_rate=fee_rate,
            slippage_rate=slippage_rate, trade_start_timestamp=timestamps[start_index])
        if result.get("status") != "COMPLETED":
            return {"status": "REJECTED", "reason": "walk_forward_window_failed",
                    "window_index": len(windows), "detail": result}
        _attach_closed_lot_metrics(result, initial_btc, initial_btc_cost_basis_usd)
        windows.append({"window": len(windows)+1,
            "warmup_start_timestamp": segment[0]["timestamp"],
            "oos_start_timestamp": cursor_timestamp,
            "first_observed_oos_timestamp": timestamps[start_index],
            "oos_end_timestamp": timestamps[end_index-1],
            "calendar_days": out_of_sample_days, "observed_oos_bars": end_index-start_index,
            "result": result})
        cursor_timestamp = end_timestamp
    if not windows:
        return {"status": "REJECTED", "reason": "insufficient_history_for_warmup_oos_and_holdout"}
    holdout_warmup_start = holdout_start_index - warmup_bars
    if holdout_warmup_start < 0 or holdout_start_index >= len(candles_1m):
        return {"status": "REJECTED", "reason": "insufficient_history_for_warmup_oos_and_holdout"}
    holdout_segment = candles_1m[holdout_warmup_start:]
    holdout = run_historical_paper_backtest(holdout_segment, initial_usd=initial_usd,
        initial_btc=initial_btc, buy_quote_usd=buy_quote_usd, fee_rate=fee_rate,
        slippage_rate=slippage_rate, trade_start_timestamp=timestamps[holdout_start_index])
    if holdout.get("status") != "COMPLETED":
        return {"status": "REJECTED", "reason": "frozen_holdout_failed", "detail": holdout}
    _attach_closed_lot_metrics(holdout, initial_btc, initial_btc_cost_basis_usd)
    frozen_holdout = {"start_timestamp": holdout_start_timestamp,
        "first_observed_timestamp": timestamps[holdout_start_index],
        "end_timestamp": timestamps[-1], "calendar_days": holdout_days,
        "observed_bars": len(candles_1m)-holdout_start_index, "result": holdout}
    scorecard = evaluate_paper_scorecard(windows, frozen_holdout)
    return {"status": "COMPLETED", "mode": "PAPER_WALK_FORWARD_AND_FROZEN_HOLDOUT",
        "parameter_fitting_performed": False, "walk_forward_window_count": len(windows),
        "walk_forward_windows": windows, "frozen_holdout": frozen_holdout,
        "scorecard": scorecard, "live_trading_authorized": False,
        "limitations": [
            "Rule engines are fixed; this is evaluation, not model training or parameter optimization.",
            "OOS and holdout boundaries use elapsed UTC calendar time; missing minutes are not synthesized.",
            "Each OOS window and final holdout starts with a fresh PAPER portfolio.",
            "The holdout is evaluated once; do not tune rules after inspecting it.",
            "Sample size and Profit Factor use fully closed FIFO entry lots; partial exits from one BUY lot count once, and open lots are excluded from these metrics.",
            "Scorecard approval only permits a separate prospective PAPER-forward phase; it never authorizes LIVE trading.",
            "Historical performance does not guarantee future results.",
        ]}
