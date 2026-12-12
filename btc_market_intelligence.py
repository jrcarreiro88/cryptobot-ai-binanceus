"""BTC market-intelligence orchestrator. Closed candles only; never places orders."""
from __future__ import annotations
from typing import Any
from strategy_brain import analyze_strategy_brain
from adaptive_market_intelligence import classify_market_regime


def _close(candle: list[Any]) -> float:
    return float(candle[4])


def _market_features(candles: list[list[Any]]) -> dict[str, Any]:
    closes = [_close(c) for c in candles]
    if len(closes) < 30 or any(x <= 0 for x in closes):
        return {"available": False, "reason": "Histórico insuficiente ou preço inválido."}
    returns = [closes[i] / closes[i-1] - 1 for i in range(1, len(closes))]
    recent = returns[-20:]
    mean = sum(recent) / len(recent)
    variance = sum((x - mean) ** 2 for x in recent) / len(recent)
    return {
        "available": True,
        "last_price": closes[-1],
        "return_1": returns[-1],
        "return_5": closes[-1] / closes[-6] - 1,
        "return_20": closes[-1] / closes[-21] - 1,
        "realized_volatility_20": variance ** 0.5,
        "high_low_range_20": max(float(c[2]) for c in candles[-20:]) /
                             min(float(c[3]) for c in candles[-20:]) - 1,
    }


def analyze_btc_market(candles_5m: list[list[Any]],
                       candles_15m: list[list[Any]],
                       candles_1d: list[list[Any]],
                       memory: Any = None) -> dict[str, Any]:
    """Combine regime, candle/trend brain and historical strategy evidence.

    The score is a rule-based evidence score, never a calibrated probability.
    HOLD is the default. A BUY is only a research candidate, not an order.
    """
    features = _market_features(candles_5m)
    result = {
        "engine": "BTC Market Intelligence",
        "engine_version": "0.1.0",
        "decision": "HOLD",
        "trade_authorized": False,
        "features": features,
        "strategy_brain": {},
        "market_regime": {},
        "memory": {},
        "reasons": [],
        "safety": ["No order execution", "No short selling", "Closed-candle input required"],
    }
    if not features.get("available"):
        result["reasons"].append(features.get("reason", "Dados insuficientes."))
        return result
    regime = classify_market_regime(candles_5m)
    brain = analyze_strategy_brain(candles_5m, candles_15m, candles_1d)
    result["market_regime"] = regime
    result["strategy_brain"] = brain
    regime_name = str(regime.get("regime", "UNAVAILABLE"))
    result["memory"]["regime"] = regime_name
    if memory is not None:
        result["memory"]["strategy_stats"] = memory.stats("multi_timeframe_candles", regime_name)
    if regime_name in {"UNAVAILABLE", "VOLATILE", "RANGE", "DOWNTREND"}:
        result["reasons"].append(regime.get("reason", "Regime não favorável ou indisponível."))
        return result
    if brain.get("decision") != "BUY":
        result["reasons"].append(brain.get("reason", "Cérebro não confirmou compra."))
        return result
    stats = result["memory"].get("strategy_stats")
    if stats and stats["eligible_for_adaptation"] and (stats["mean_r"] is None or stats["mean_r"] <= 0):
        result["reasons"].append("Memória histórica não confirma vantagem nesta condição de mercado.")
        return result
    result["decision"] = "BUY_CANDIDATE"
    result["reasons"].append("Regime e confluência técnica alinhados; candidato para filtros de risco externos.")
    result["trade_authorized"] = False
    return result
