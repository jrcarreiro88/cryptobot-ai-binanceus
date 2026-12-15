"""Fail-closed coordinator for BUY, SELL and market-regime research engines.

This module only combines research outputs. It never places orders.
"""
from __future__ import annotations

from typing import Any, Dict


def coordinate_decision(
    buy_result: Dict[str, Any],
    sell_result: Dict[str, Any],
    regime_result: Dict[str, Any],
    *,
    has_position: bool,
    free_btc: float,
) -> Dict[str, Any]:
    """Return BUY/SELL/HOLD research decision, defaulting to HOLD on ambiguity."""
    result = {
        "action": "HOLD",
        "reason": "insufficient_or_conflicting_evidence",
        "evidence": [],
        "execution_allowed": False,
        "short_allowed": False,
    }
    if not all(isinstance(x, dict) for x in (buy_result, sell_result, regime_result)):
        return {**result, "reason": "invalid_engine_output"}
    if not isinstance(has_position, bool):
        return {**result, "reason": "invalid_position_state"}
    try:
        inventory = float(free_btc)
    except (TypeError, ValueError):
        return {**result, "reason": "invalid_free_btc"}
    if inventory < 0 or inventory != inventory or inventory == float("inf"):
        return {**result, "reason": "invalid_free_btc"}

    regime = regime_result.get("regime")
    if regime not in {"TREND_UP", "TREND_DOWN", "RANGE", "HIGH_VOLATILITY", "UNKNOWN"}:
        return {**result, "reason": "unknown_market_regime"}
    if regime in {"RANGE", "HIGH_VOLATILITY", "UNKNOWN"}:
        return {**result, "reason": "market_regime_blocks_new_risk", "regime": regime}

    buy_signal = buy_result.get("action") == "BUY"
    sell_signal = sell_result.get("action") == "SELL"
    buy_ok = buy_result.get("execution_allowed") is False and buy_result.get("probability") is None
    sell_ok = sell_result.get("execution_allowed") is False and sell_result.get("short_allowed") is False

    if buy_signal and sell_signal:
        return {**result, "reason": "conflicting_buy_and_sell_signals", "regime": regime}
    if buy_signal:
        if has_position:
            return {**result, "reason": "position_already_open", "regime": regime}
        if inventory > 0:
            return {**result, "reason": "free_btc_inventory_conflicts_with_flat_state", "regime": regime}
        if regime != "TREND_UP" or not regime_result.get("allow_buy_research", False):
            return {**result, "reason": "regime_does_not_confirm_buy", "regime": regime}
        if not buy_ok:
            return {**result, "reason": "buy_engine_output_not_research_only", "regime": regime}
        return {
            **result,
            "action": "BUY",
            "reason": "buy_setup_and_uptrend_research_confirmed",
            "evidence": list(buy_result.get("evidence", [])) + list(regime_result.get("evidence", [])),
            "regime": regime,
        }

    if sell_signal:
        if not has_position or inventory <= 0:
            return {**result, "reason": "no_sellable_spot_inventory", "regime": regime}
        if regime != "TREND_DOWN" or not regime_result.get("allow_sell_research", False):
            return {**result, "reason": "regime_does_not_confirm_sell", "regime": regime}
        if not sell_ok or float(sell_result.get("sellable_btc", 0.0)) > inventory:
            return {**result, "reason": "sell_engine_inventory_or_safety_check_failed", "regime": regime}
        return {
            **result,
            "action": "SELL",
            "reason": "sell_setup_and_downtrend_research_confirmed",
            "evidence": list(sell_result.get("evidence", [])) + list(regime_result.get("evidence", [])),
            "regime": regime,
            "sellable_btc": min(inventory, float(sell_result.get("sellable_btc", 0.0))),
        }

    return {**result, "reason": "no_engine_signal", "regime": regime}
