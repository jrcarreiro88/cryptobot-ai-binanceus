"""Fail-closed PAPER scorecard based on fully closed FIFO entry lots."""
from __future__ import annotations
from math import isfinite
from typing import Any

def _number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value)

def _score_block(name: str, result: dict[str, Any], *, min_trades: int,
                 min_profit_factor: float, max_drawdown_pct: float) -> dict[str, Any]:
    count = result.get("closed_entry_lot_count")
    status = result.get("realized_metrics_status")
    pf = result.get("closed_entry_lot_profit_factor")
    pnl = result.get("closed_entry_lot_net_pnl_usd")
    net_pnl = result.get("net_pnl_usd")
    drawdown = result.get("max_drawdown_pct")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return {"block": name, "status": "REJECTED", "reason": "invalid_closed_entry_lot_count"}
    base = {"block": name, "closed_entry_lot_count": count,
            "closed_entry_lot_profit_factor": pf, "closed_entry_lot_net_pnl_usd": pnl,
            "net_pnl_usd": net_pnl, "max_drawdown_pct": drawdown}
    if count < min_trades:
        return {**base, "status": "INSUFFICIENT_SAMPLE", "reason": "below_minimum_closed_entry_lots"}
    if status != "OK":
        return {**base, "status": "REJECTED", "reason": "realized_metrics_unavailable"}
    if not ((_number(pf) or (isinstance(pf, float) and pf == float("inf"))) and _number(pnl) and _number(net_pnl) and _number(drawdown)):
        return {**base, "status": "REJECTED", "reason": "invalid_or_missing_metrics"}
    failures = []
    if not pf > min_profit_factor:
        failures.append("profit_factor_below_threshold")
    if pnl <= 0 or net_pnl <= 0:
        failures.append("non_positive_net_profit")
    if drawdown > max_drawdown_pct:
        failures.append("drawdown_above_limit")
    if failures:
        return {**base, "status": "REJECTED", "reason": failures}
    return {**base, "status": "PASS", "reason": "all_frozen_thresholds_met"}

def evaluate_paper_scorecard(walk_forward_windows: list[dict[str, Any]],
    frozen_holdout: dict[str, Any], *, min_realized_trades: int = 20,
    min_profit_factor: float = 1.0, max_drawdown_pct: float = 25.0) -> dict[str, Any]:
    if isinstance(min_realized_trades, bool) or not isinstance(min_realized_trades, int) or min_realized_trades < 1 or not _number(min_profit_factor) or min_profit_factor < 0 or not _number(max_drawdown_pct) or max_drawdown_pct < 0:
        return {"status": "REJECTED", "reason": "invalid_scorecard_configuration", "live_trading_authorized": False}
    if not isinstance(walk_forward_windows, list) or not walk_forward_windows:
        return {"status": "REJECTED", "reason": "missing_walk_forward_windows", "live_trading_authorized": False}
    if not isinstance(frozen_holdout, dict) or not isinstance(frozen_holdout.get("result"), dict):
        return {"status": "REJECTED", "reason": "missing_frozen_holdout", "live_trading_authorized": False}
    blocks = []
    for item in walk_forward_windows:
        if not isinstance(item, dict) or not isinstance(item.get("result"), dict):
            return {"status": "REJECTED", "reason": "invalid_walk_forward_block", "live_trading_authorized": False}
        blocks.append(_score_block(f"WF_{item.get('window', len(blocks)+1)}", item["result"],
            min_trades=min_realized_trades, min_profit_factor=min_profit_factor, max_drawdown_pct=max_drawdown_pct))
    blocks.append(_score_block("FROZEN_HOLDOUT", frozen_holdout["result"],
        min_trades=min_realized_trades, min_profit_factor=min_profit_factor, max_drawdown_pct=max_drawdown_pct))
    statuses = [x["status"] for x in blocks]
    overall = ("REJECTED" if "REJECTED" in statuses else
               "INSUFFICIENT_SAMPLE" if "INSUFFICIENT_SAMPLE" in statuses else
               "APPROVED_FOR_PAPER_FORWARD")
    return {"status": overall, "blocks": blocks,
        "thresholds": {"min_closed_entry_lots": min_realized_trades,
        "profit_factor_strictly_greater_than": min_profit_factor,
        "max_drawdown_pct": max_drawdown_pct,
        "closed_lot_and_total_net_pnl_must_be_positive": True},
        "live_trading_authorized": False,
        "next_step": "Run a prospective frozen-rule PAPER-forward observation; this scorecard never enables LIVE." if overall == "APPROVED_FOR_PAPER_FORWARD" else "Do not promote; investigate failed or insufficient blocks without tuning on holdout."}
