"""Expanded, cost-aware BTC strategy discovery lab; never routes orders."""
from __future__ import annotations
from itertools import product
from typing import Any
import numpy as np

FAMILIES = ("momentum", "breakout", "mean_reversion", "trend_pullback")
LOOKBACKS = (6, 9, 12, 18, 24, 36, 48, 72)
THRESHOLDS = (0.001, 0.0015, 0.002, 0.0025, 0.003, 0.004, 0.005, 0.006, 0.008, 0.01)
HORIZONS = (3, 6, 9, 12, 18, 24, 36)
EXPECTED_CANDIDATES = len(FAMILIES) * len(LOOKBACKS) * len(THRESHOLDS) * len(HORIZONS)


def generate_candidates():
    """Return a deterministic, duplicate-free grid (4 x 8 x 10 x 7 = 2,240)."""
    return [
        {"family": family, "lookback": lookback, "threshold": threshold, "horizon": horizon}
        for family, lookback, threshold, horizon in product(FAMILIES, LOOKBACKS, THRESHOLDS, HORIZONS)
    ]


def _required_history(family, lookback):
    return max(50, 3 * lookback if family == "trend_pullback" else lookback + 1)


def _ema(values, period):
    if len(values) < period:
        return None
    alpha = 2.0 / (period + 1.0)
    value = float(np.mean(values[:period]))
    for item in values[period:]:
        value = alpha * float(item) + (1.0 - alpha) * value
    return value


def _signal(candles, i, family, threshold, lookback):
    history = _required_history(family, lookback)
    rows = candles[i-history+1:i+1]
    closes = np.asarray([float(x[4]) for x in rows], dtype=float)
    if len(closes) < history or np.any(closes <= 0):
        return False
    current = float(closes[-1])
    prior = float(closes[-lookback-1])
    momentum = current / prior - 1.0
    if family == "momentum":
        return momentum > threshold
    if family == "breakout":
        prior_high = max(float(x[2]) for x in candles[i-lookback:i])
        return current > prior_high * (1.0 + threshold * 0.1)
    if family == "mean_reversion":
        return momentum < -threshold and current < float(np.mean(closes[-lookback:]))
    if family == "trend_pullback":
        fast = _ema(closes[-2*lookback:], lookback)
        slow = _ema(closes, 3*lookback)
        prior_close = float(closes[-2])
        return (fast is not None and slow is not None and fast > slow
                and current > fast and prior_close <= fast * (1.0 + threshold))
    raise ValueError("Família de estratégia desconhecida.")


def _build_gap_prefix(candles):
    prefix = [0]
    for j in range(len(candles)-1):
        prefix.append(prefix[-1] + int(int(candles[j+1][0])-int(candles[j][0]) != 300_000))
    return prefix


def _simulate(candles, indices, family, threshold, lookback, horizon, fee, slippage, gap_prefix=None):
    trades = []
    last_exit = -1
    allowed = set(int(x) for x in indices)
    if gap_prefix is None:
        gap_prefix = _build_gap_prefix(candles)
    history = _required_history(family, lookback)
    for raw_i in indices:
        i = int(raw_i)
        exit_i = i + horizon
        if (i < history-1 or exit_i >= len(candles) or exit_i not in allowed
                or i+1 not in allowed or i <= last_exit):
            continue
        # Purge any signal, entry or holding window that crosses a missing 5m candle.
        if gap_prefix[exit_i] - gap_prefix[i-history+1] > 0:
            continue
        if not _signal(candles, i, family, threshold, lookback):
            continue
        entry = float(candles[i+1][1]) * (1.0 + slippage)
        exit_price = float(candles[exit_i][4]) * (1.0 - slippage)
        if entry <= 0 or exit_price <= 0:
            continue
        net_return = (exit_price * (1.0-fee)) / (entry * (1.0+fee)) - 1.0
        trades.append(net_return)
        last_exit = exit_i
    if not trades:
        return {"trades": 0, "net_return": 0.0, "win_rate": 0.0,
                "profit_factor": 0.0, "max_drawdown": 0.0}
    equity = peak = 1.0
    max_dd = gains = losses = 0.0
    for value in trades:
        equity *= 1.0 + value
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak-equity)/peak if peak else 0.0)
        if value > 0:
            gains += value
        elif value < 0:
            losses += abs(value)
    return {"trades": len(trades), "net_return": float(equity-1.0),
            "win_rate": sum(x > 0 for x in trades)/len(trades),
            "profit_factor": gains/losses if losses else (999.0 if gains else 0.0),
            "max_drawdown": float(max_dd)}


def run_strategy_lab(candles: list[list[Any]], *, fee_per_side=0.0002,
                     slippage_per_side=0.0005, min_validation_trades=30,
                     max_candidates=None):
    """Screen the full grid on train/validation; inspect only one selected holdout once.

    Walk-forward is a separate gate. This broad search never authorizes execution.
    """
    if len(candles) < 1000:
        raise ValueError("Laboratório expandido exige ao menos 1.000 candles.")
    if fee_per_side < 0 or slippage_per_side < 0:
        raise ValueError("Custos inválidos.")
    n = len(candles)
    a, b = int(n*0.60), int(n*0.80)
    splits = {
        "train": np.arange(0, max(0, a-36), dtype=int),
        "validation": np.arange(min(n, a+36), max(min(n, a+36), b-36), dtype=int),
        "test": np.arange(min(n, b+36), n-36, dtype=int),
    }
    if min(len(x) for x in splits.values()) < 100:
        raise ValueError("Partições temporais insuficientes.")
    candidates = generate_candidates()
    if max_candidates is not None:
        if max_candidates < 1:
            raise ValueError("max_candidates deve ser positivo.")
        candidates = candidates[:max_candidates]
    gap_prefix = _build_gap_prefix(candles)
    ranked = []
    for candidate in candidates:
        family, lookback = candidate["family"], candidate["lookback"]
        threshold, horizon = candidate["threshold"], candidate["horizon"]
        metrics = {
            name: _simulate(candles, idx, family, threshold, lookback, horizon,
                            fee_per_side, slippage_per_side, gap_prefix)
            for name, idx in splits.items() if name != "test"
        }
        train, val = metrics["train"], metrics["validation"]
        eligible = (train["trades"] >= min_validation_trades
                    and val["trades"] >= min_validation_trades
                    and val["net_return"] > 0 and val["profit_factor"] > 1.0
                    and val["max_drawdown"] <= 0.20)
        ranked.append({**candidate, "metrics": metrics,
                       "eligible_on_validation": bool(eligible)})
    ranked.sort(key=lambda x: (
        x["eligible_on_validation"], x["metrics"]["validation"]["profit_factor"],
        x["metrics"]["validation"]["net_return"],
        -x["metrics"]["validation"]["max_drawdown"]), reverse=True)
    winner = next((x for x in ranked if x["eligible_on_validation"]), None)
    selected = None
    if winner is not None:
        test = _simulate(candles, splits["test"], winner["family"], winner["threshold"],
                         winner["lookback"], winner["horizon"], fee_per_side,
                         slippage_per_side, gap_prefix)
        selected = {**winner, "metrics": {**winner["metrics"], "test": test}}
    test_passed = bool(selected and selected["metrics"]["test"]["trades"] >= min_validation_trades
                       and selected["metrics"]["test"]["net_return"] > 0
                       and selected["metrics"]["test"]["profit_factor"] > 1.0
                       and selected["metrics"]["test"]["max_drawdown"] <= 0.20)
    return {
        "candidate_count": len(candidates), "grid_size": EXPECTED_CANDIDATES,
        "family_count": len(FAMILIES), "parameter_grid": {
            "lookbacks": LOOKBACKS, "thresholds": THRESHOLDS, "horizons": HORIZONS,
            "families": FAMILIES},
        "costs": {"fee_per_side": fee_per_side, "slippage_per_side": slippage_per_side},
        "split_sizes": {k: len(v) for k, v in splits.items()},
        "ranking_basis": "train/validation screening only; untouched final test evaluated once for the selected candidate",
        "selected": selected, "top_validation": ranked[:20],
        "eligible_count": sum(x["eligible_on_validation"] for x in ranked),
        "test_passed": test_passed, "trade_authorized": False,
        "warning": "Broad parameter search is vulnerable to multiple-testing/overfitting. A candidate must also pass independent walk-forward, replication and live shadow testing. No live authorization."
    }


def main():
    import argparse, json
    from pathlib import Path
    from train_ml_brain import fetch_closed_candles
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--fee", type=float, default=0.0002)
    parser.add_argument("--slippage-bps", type=float, default=5.0)
    parser.add_argument("--out", default="artifacts/strategy_lab.json")
    args = parser.parse_args()
    candles = fetch_closed_candles(args.days)
    result = run_strategy_lab(candles, fee_per_side=args.fee,
                              slippage_per_side=args.slippage_bps/10000)
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, allow_nan=False))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
