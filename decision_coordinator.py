"""Fail-closed coordinator for BUY, SELL and market-regime research engines.

This module only combines research outputs. It never places orders.
"""
from __future__ import annotations

from math import isfinite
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
    if isinstance(free_btc, bool):
        return {**result, "reason": "invalid_free_btc"}
    try:
        inventory = float(free_btc)
    except (TypeError, ValueError):
        return {**result, "reason": "invalid_free_btc"}
    if not isfinite(inventory) or inventory < 0:
        return {**result, "reason": "invalid_free_btc"}

    for payload in (buy_result, sell_result, regime_result):
        evidence = payload.get("evidence", [])
        if not isinstance(evidence, list) or any(not isinstance(item, str) for item in evidence):
            return {**result, "reason": "invalid_engine_evidence"}
    buy_action = buy_result.get("action")
    sell_action = sell_result.get("action")
    if (not isinstance(buy_action, str) or buy_action not in {"BUY", "HOLD"}
            or not isinstance(sell_action, str) or sell_action not in {"SELL", "HOLD"}):
        return {**result, "reason": "invalid_engine_action"}
    if regime_result.get("execution_allowed") is not False:
        return {**result, "reason": "regime_engine_not_research_only"}

    regime = regime_result.get("regime")
    if not isinstance(regime, str) or regime not in {"TREND_UP", "TREND_DOWN", "RANGE", "HIGH_VOLATILITY", "UNKNOWN"}:
        return {**result, "reason": "unknown_market_regime"}
    # RANGE/UNKNOWN block new decisions. HIGH_VOLATILITY blocks BUY, but
    # must not automatically veto a confirmed, inventory-backed risk-reducing SELL.
    if regime in {"RANGE", "UNKNOWN"}:
        return {**result, "reason": "market_regime_blocks_new_risk", "regime": regime}

    buy_permission = regime_result.get("allow_buy_research")
    sell_permission = regime_result.get("allow_sell_research")
    if not isinstance(buy_permission, bool) or not isinstance(sell_permission, bool):
        return {**result, "reason": "invalid_regime_research_permission", "regime": regime}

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
        if regime != "TREND_UP" or buy_permission is not True:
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
        # In high volatility, allow only a validated SELL against existing
        # free spot inventory; never permit a new BUY from that regime.
        high_volatility_exit = regime == "HIGH_VOLATILITY"
        if not high_volatility_exit and (regime != "TREND_DOWN" or sell_permission is not True):
            return {**result, "reason": "regime_does_not_confirm_sell", "regime": regime}
        raw_sell_quantity = sell_result.get("sellable_btc", 0.0)
        raw_engine_inventory = sell_result.get("free_btc")
        if isinstance(raw_sell_quantity, bool) or isinstance(raw_engine_inventory, bool):
            return {**result, "reason": "sell_engine_inventory_or_safety_check_failed", "regime": regime}
        try:
            requested_sell_btc = float(raw_sell_quantity)
            engine_inventory = float(raw_engine_inventory)
        except (TypeError, ValueError):
            return {**result, "reason": "sell_engine_inventory_or_safety_check_failed", "regime": regime}
        sell_evidence = sell_result.get("evidence", [])
        if (not sell_ok or not isfinite(requested_sell_btc)
                or not isfinite(engine_inventory) or engine_inventory <= 0
                or requested_sell_btc <= 0 or requested_sell_btc > inventory
                or requested_sell_btc > engine_inventory or not sell_evidence):
            return {**result, "reason": "sell_engine_inventory_or_safety_check_failed", "regime": regime}
        return {
            **result,
            "action": "SELL",
            "reason": (
                "high_volatility_risk_reduction_sell"
                if high_volatility_exit
                else "sell_setup_and_downtrend_research_confirmed"
            ),
            "evidence": list(sell_result.get("evidence", [])) + list(regime_result.get("evidence", [])),
            "regime": regime,
            "sellable_btc": requested_sell_btc,
        }

    return {**result, "reason": "no_engine_signal", "regime": regime}
