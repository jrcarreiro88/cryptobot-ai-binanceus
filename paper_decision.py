"""Execution-free decision adapter connecting closed candles to PAPER intents.

BUY requires an explicit upstream entry authorization; this module does not
invent an entry strategy. SELL requires the deterministic Profit Runner's
confirmed reversal. This module never talks to an exchange.
"""
from __future__ import annotations

from typing import Any, Sequence

from intelligent_profit_runner import ProfitRunnerState, evaluate_profit_runner


def evaluate_paper_intent(
    candles: Sequence[Sequence[Any]],
    *,
    has_position: bool,
    entry_authorized: bool = False,
    runner_state: ProfitRunnerState | dict[str, Any] | None = None,
) -> dict[str, Any]:
    if has_position:
        result = evaluate_profit_runner(candles, runner_state)
        decision = result["decision"]
        return {
            "intent": "SELL" if decision == "SELL" else "HOLD",
            "reason": result["reason"],
            "runner": result,
            "execution_allowed": decision == "SELL" and result.get("ready") is True,
        }

    if entry_authorized:
        return {
            "intent": "BUY",
            "reason": "Entrada autorizada explicitamente pelo motor de entrada externo.",
            "runner": None,
            "execution_allowed": True,
        }

    return {
        "intent": "HOLD",
        "reason": "Sem posição e sem autorização explícita de entrada.",
        "runner": None,
        "execution_allowed": False,
    }
