"""Research-only orchestration of the four BTC Spot engines into PAPER.

Signals are calculated from the latest CLOSED 5m/15m candles. The caller must
supply the subsequent 1m candle OPEN as execution_price to avoid same-candle
look-ahead. This module has no exchange, network, credentials, or live-order code.
"""
from __future__ import annotations

from math import isfinite
from typing import Any

from decision_coordinator import coordinate_decision
from intelligent_buy_engine import evaluate_buy_intelligence
from intelligent_sell_engine import evaluate_sell_intelligence
from market_regime_intelligence import classify_market_regime
from paper_engine import PaperEngine


MINUTE_MS = 60_000
TIMEFRAME_DURATION_MS = {
    "5m": 5 * MINUTE_MS,
    "15m": 15 * MINUTE_MS,
}


def _valid_execution_price(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(value)
        and value > 0
    )


def run_paper_step(
    *,
    paper: PaperEngine,
    candles_5m: list[dict[str, Any]],
    candles_15m: list[dict[str, Any]],
    next_1m_open: float,
    execution_timestamp: int,
    buy_quote_usd: float,
    fee_rate_per_side: float | None = None,
    slippage_rate_per_side: float | None = None,
) -> dict[str, Any]:
    """Evaluate closed higher-timeframe bars and simulate at the next 1m open."""
    if not isinstance(paper, PaperEngine):
        return {"status": "REJECTED", "reason": "invalid_paper_engine", "mode": "PAPER"}
    # Validate containers before passing them to engines or journaling. Without
    # this guard, None/non-mapping rows can raise after partial processing.
    if (not isinstance(candles_5m, list) or not isinstance(candles_15m, list)
            or any(not isinstance(row, dict) for row in candles_5m)
            or any(not isinstance(row, dict) for row in candles_15m)):
        return {"status": "REJECTED", "reason": "invalid_candle_input", "mode": "PAPER"}
    if not _valid_execution_price(next_1m_open):
        return {"status": "REJECTED", "reason": "invalid_next_1m_open", "mode": "PAPER"}
    if (isinstance(execution_timestamp, bool) or not isinstance(execution_timestamp, int)
            or execution_timestamp < 0):
        return {"status": "REJECTED", "reason": "invalid_execution_timestamp", "mode": "PAPER"}
    if (isinstance(buy_quote_usd, bool) or not isinstance(buy_quote_usd, (int, float))
            or not isfinite(buy_quote_usd) or buy_quote_usd <= 0):
        return {"status": "REJECTED", "reason": "invalid_buy_budget", "mode": "PAPER"}

    fee_rate_per_side = paper.fee_rate if fee_rate_per_side is None else fee_rate_per_side
    slippage_rate_per_side = paper.slippage_rate if slippage_rate_per_side is None else slippage_rate_per_side
    for name, value in (("fee_rate_per_side", fee_rate_per_side), ("slippage_rate_per_side", slippage_rate_per_side)):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not isfinite(value) or value < 0 or value >= 1):
            return {"status": "REJECTED", "reason": "invalid_" + name, "mode": "PAPER"}
    # Candle timestamps are Unix milliseconds at BAR OPEN, not bar close.
    # Require the full higher-timeframe interval to have elapsed before the
    # next 1m open can be used as the simulated execution event.
    for timeframe, rows in (("5m", candles_5m), ("15m", candles_15m)):
        if rows:
            signal_timestamp = rows[-1].get("timestamp")
            if (isinstance(signal_timestamp, bool)
                    or not isinstance(signal_timestamp, int)
                    or signal_timestamp < 0):
                return {
                    "status": "REJECTED",
                    "reason": "invalid_" + timeframe + "_signal_timestamp",
                    "mode": "PAPER",
                }
            candle_close_timestamp = signal_timestamp + TIMEFRAME_DURATION_MS[timeframe]
            if execution_timestamp < candle_close_timestamp:
                return {
                    "status": "REJECTED",
                    "reason": "execution_before_" + timeframe + "_close",
                    "mode": "PAPER",
                }

    # Explicit engine costs must match the PAPER fill model exactly.
    if (abs(float(fee_rate_per_side) - paper.fee_rate) > 1e-12
            or abs(float(slippage_rate_per_side) - paper.slippage_rate) > 1e-12):
        return {"status": "REJECTED", "reason": "paper_cost_model_mismatch", "mode": "PAPER"}

    regime = classify_market_regime(candles_15m)
    buy = evaluate_buy_intelligence(
        candles_5m,
        fee_rate_per_side=fee_rate_per_side,
        slippage_rate_per_side=slippage_rate_per_side,
    )
    sell = evaluate_sell_intelligence(
        candles_5m,
        free_btc=paper.btc_balance,
        fee_rate_per_side=fee_rate_per_side,
        slippage_rate_per_side=slippage_rate_per_side,
    )
    has_position = paper.btc_balance > 0
    decision = coordinate_decision(
        buy, sell, regime,
        has_position=has_position,
        free_btc=paper.btc_balance,
    )

    if decision["action"] == "BUY":
        trade = paper.process_decision(
            action="BUY", price=float(next_1m_open),
            timestamp=execution_timestamp,
            quote_amount=min(float(buy_quote_usd), paper.usd_balance),
        ) if paper.usd_balance > 0 else {
            "status": "NO_TRADE", "reason": "no_paper_usd", "mode": "PAPER"
        }
    elif decision["action"] == "SELL":
        quantity = min(float(decision["sellable_btc"]), paper.btc_balance)
        trade = paper.process_decision(
            action="SELL", price=float(next_1m_open),
            timestamp=execution_timestamp, sell_btc=quantity,
        )
    else:
        trade = paper.process_decision(
            action="HOLD", price=float(next_1m_open),
            timestamp=execution_timestamp,
        )

    def closed_context(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Store only a compact snapshot of bars already supplied as closed.
        fields = ("timestamp", "open", "high", "low", "close", "volume")
        return [
            {key: row[key] for key in fields if key in row}
            for row in rows[-3:]
        ]

    event = {
        "decision_schema_version": 1,
        "strategy_components": [
            "market_regime_intelligence",
            "intelligent_buy_engine",
            "intelligent_sell_engine",
            "decision_coordinator",
        ],
        "timestamp": execution_timestamp,
        "fee_rate_per_side": float(fee_rate_per_side),
        "slippage_rate_per_side": float(slippage_rate_per_side),
        "buy_quote_budget_usd": float(buy_quote_usd),
        "usd_balance_before": float(paper.usd_balance) + (
            float(trade.get("quote_spent_usd", 0.0)) if trade.get("action") == "BUY" else 0.0
        ) - (float(trade.get("net_usd", 0.0)) if trade.get("action") == "SELL" else 0.0),
        "usd_balance_after": float(paper.usd_balance),
        "closed_5m_context": closed_context(candles_5m),
        "closed_15m_context": closed_context(candles_15m),
        "signal_5m_timestamp": candles_5m[-1].get("timestamp") if candles_5m else None,
        "signal_15m_timestamp": candles_15m[-1].get("timestamp") if candles_15m else None,
        "reference_execution_price": float(next_1m_open),
        "market_regime": regime.get("regime"),
        "buy_action": buy.get("action"),
        "buy_reason": buy.get("reason"),
        "buy_evidence": list(buy.get("evidence", [])),
        "sell_action": sell.get("action"),
        "sell_reason": sell.get("reason"),
        "sell_evidence": list(sell.get("evidence", [])),
        "decision_action": decision.get("action"),
        "decision_reason": decision.get("reason"),
        "decision_evidence": list(decision.get("evidence", [])),
        "trade_status": trade.get("status"),
        "trade_action": trade.get("action"),
        "position_btc_before": float(paper.btc_balance) - float(trade.get("btc_delta", 0.0)),
        "position_btc_after": float(paper.btc_balance),
        "mode": "PAPER",
    }
    paper.decision_history.append(event)

    return {
        "status": trade.get("status", "REJECTED"),
        "mode": "PAPER",
        "decision": decision,
        "regime": regime,
        "buy": buy,
        "sell": sell,
        "trade": trade,
        "decision_event": event,
        "portfolio": paper.snapshot(float(next_1m_open)),
    }
