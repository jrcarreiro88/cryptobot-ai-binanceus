"""Execution-free decision adapter connecting closed candles to PAPER intents.

BUY requires an explicit BUY decision with valid structural levels from the
multi-timeframe entry analyzer (or a legacy explicit authorization). SELL
requires the deterministic Profit Runner's confirmed reversal. This module
never talks to an exchange.
"""
from __future__ import annotations

from typing import Any, Sequence

from intelligent_profit_runner import ProfitRunnerState, evaluate_profit_runner


def evaluate_paper_intent(
    candles: Sequence[Sequence[Any]],
    *,
    has_position: bool,
    entry_authorized: bool = False,
    entry_analysis: dict[str, Any] | None = None,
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

    if isinstance(entry_analysis, dict) and entry_analysis.get("signal") == "BUY":
        try:
            entry = float(entry_analysis["entry_price"])
            stop = float(entry_analysis["stop_price"])
            target = float(entry_analysis["target_price"])
        except (KeyError, TypeError, ValueError):
            entry = stop = target = 0.0
        if 0 < stop < entry < target:
            return {
                "intent": "BUY",
                "reason": str(entry_analysis.get("reason", "Entrada BUY confirmada pelo analisador multi-timeframe.")),
                "runner": None,
                "entry": {
                    "entry_price": entry,
                    "stop_price": stop,
                    "target_price": target,
                    "setup_type": entry_analysis.get("setup_type"),
                    "reward_risk": entry_analysis.get("reward_risk"),
                    "confluence_score": entry_analysis.get("confluence_score"),
                    "required_confluences": entry_analysis.get("required_confluences"),
                },
                "execution_allowed": True,
                "source": "neo_wilder_entry_analysis",
            }
        return {
            "intent": "HOLD",
            "reason": "BUY recebido, mas os níveis de entrada/stop/alvo são inválidos ou incompletos.",
            "runner": None,
            "execution_allowed": False,
            "source": "invalid_entry_analysis",
        }

    if entry_authorized:
        return {
            "intent": "BUY",
            "reason": "Entrada autorizada explicitamente pelo motor de entrada externo.",
            "runner": None,
            "execution_allowed": True,
            "source": "external_entry_authorization",
        }

    return {
        "intent": "HOLD",
        "reason": "Sem posição e sem sinal BUY válido do analisador.",
        "runner": None,
        "execution_allowed": False,
        "source": "no_entry_signal",
    }
