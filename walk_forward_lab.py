"""Two-stage expanded walk-forward validation; never authorizes orders."""
from __future__ import annotations
from typing import Any
import numpy as np
from strategy_lab import (_build_gap_prefix, _simulate, generate_candidates,
                          EXPECTED_CANDIDATES)


def run_walk_forward(candles: list[list[Any]], *, fee_per_side=0.0002,
                     slippage_per_side=0.0005, folds=5, shortlist_size=100,
                     min_total_trades=100, min_fold_trades=10,
                     min_positive_folds=4, max_fold_drawdown=0.20):
    n = len(candles)
    if n < 3000:
        raise ValueError("Walk-forward expandido exige ao menos 3.000 candles.")
    if folds < 3 or fee_per_side < 0 or slippage_per_side < 0 or shortlist_size < 1:
        raise ValueError("Parâmetros inválidos para walk-forward.")
    if not 1 <= min_positive_folds <= folds:
        raise ValueError("min_positive_folds inválido.")
    candidates = generate_candidates()
    gap_prefix = _build_gap_prefix(candles)
    train_end = int(n*0.60)
    validation_start = train_end + 36
    holdout_start = int(n*0.80)
    train_indices = np.arange(0, max(0, train_end-36), dtype=int)
    if len(train_indices) < 500 or holdout_start-validation_start < folds*min_fold_trades*36:
        raise ValueError("Histórico insuficiente para treino, folds e holdout.")
    # Stage 1: cheap chronological pre-screen. Only training data determines shortlist.
    pre_ranked = []
    for c in candidates:
        m = _simulate(candles, train_indices, c["family"], c["threshold"],
                      c["lookback"], c["horizon"], fee_per_side,
                      slippage_per_side, gap_prefix)
        pre_ranked.append({**c, "train_metrics": m})
    pre_ranked.sort(key=lambda x: (x["train_metrics"]["net_return"],
                                   x["train_metrics"]["profit_factor"],
                                   -x["train_metrics"]["max_drawdown"]), reverse=True)
    shortlist = pre_ranked[:min(shortlist_size, len(pre_ranked))]
    # Stage 2: rolling validation folds. Final 20% remains untouched.
    bounds = np.linspace(validation_start, holdout_start-36, folds+1, dtype=int)
    fold_indices = [np.arange(int(bounds[k]), int(bounds[k+1]), dtype=int)
                    for k in range(folds)]
    holdout_indices = np.arange(holdout_start, n-36, dtype=int)
    evaluated = []
    for c in shortlist:
        metrics = [_simulate(candles, idx, c["family"], c["threshold"],
                             c["lookback"], c["horizon"], fee_per_side,
                             slippage_per_side, gap_prefix) for idx in fold_indices]
        positive = sum(m["trades"] >= min_fold_trades and m["net_return"] > 0
                       and m["profit_factor"] > 1 for m in metrics)
        trades = sum(m["trades"] for m in metrics)
        median_pf = float(np.median([m["profit_factor"] for m in metrics]))
        worst_dd = max(m["max_drawdown"] for m in metrics)
        net = float(np.prod([1.0+m["net_return"] for m in metrics])-1.0)
        eligible = (trades >= min_total_trades and positive >= min_positive_folds
                    and median_pf > 1.0 and net > 0 and worst_dd <= max_fold_drawdown)
        evaluated.append({**c, "folds": metrics, "positive_folds": positive,
                          "total_trades": trades, "median_fold_profit_factor": median_pf,
                          "total_net_return": net, "worst_fold_drawdown": worst_dd,
                          "eligible_on_walk_forward": bool(eligible)})
    evaluated.sort(key=lambda x: (
        x["eligible_on_walk_forward"], x["positive_folds"],
        x["median_fold_profit_factor"], x["total_net_return"],
        -x["worst_fold_drawdown"]), reverse=True)
    winner = next((x for x in evaluated if x["eligible_on_walk_forward"]), None)
    selected = None
    holdout_passed = False
    if winner:
        c = winner
        holdout = _simulate(candles, holdout_indices, c["family"], c["threshold"],
                            c["lookback"], c["horizon"], fee_per_side,
                            slippage_per_side, gap_prefix)
        holdout_passed = bool(holdout["trades"] >= min_fold_trades
                              and holdout["net_return"] > 0
                              and holdout["profit_factor"] > 1.0
                              and holdout["max_drawdown"] <= max_fold_drawdown)
        selected = {k: v for k, v in winner.items() if k != "folds"}
        selected["folds"] = winner["folds"]
        selected["untouched_holdout"] = holdout
    return {
        "candidate_count": len(candidates), "grid_size": EXPECTED_CANDIDATES,
        "shortlist_size": len(shortlist), "walk_forward_evaluated": len(evaluated),
        "fold_count": folds, "costs": {"fee_per_side": fee_per_side,
                                       "slippage_per_side": slippage_per_side},
        "train_range": [0, train_end], "validation_range": [validation_start, holdout_start],
        "holdout_start_index": holdout_start,
        "selection_rule": "Pre-screen on first 60% only; evaluate top training candidates on five chronological folds in 60-80%; inspect final 20% once for the single walk-forward winner.",
        "selected": selected,
        "top_validation": [{k: v for k, v in x.items() if k != "folds"} for x in evaluated[:20]],
        "walk_forward_passed": winner is not None, "holdout_passed": holdout_passed,
        "research_passed": bool(winner is not None and holdout_passed),
        "trade_authorized": False,
        "warning": "Shortlisting 2,240 candidates still creates selection bias. Require independent replication, multiple-testing controls and live shadow forward testing; never authorizes live orders."
    }


def main():
    import argparse, json
    from pathlib import Path
    from train_ml_brain import fetch_closed_candles
    p = argparse.ArgumentParser()
    p.add_argument("--days", type=int, default=180)
    p.add_argument("--fee", type=float, default=0.0002)
    p.add_argument("--slippage-bps", type=float, default=5.0)
    p.add_argument("--folds", type=int, default=5)
    p.add_argument("--shortlist-size", type=int, default=100)
    p.add_argument("--out", default="artifacts/walk_forward.json")
    a = p.parse_args()
    report = run_walk_forward(fetch_closed_candles(a.days), fee_per_side=a.fee,
                              slippage_per_side=a.slippage_bps/10000,
                              folds=a.folds, shortlist_size=a.shortlist_size)
    path = Path(a.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, allow_nan=False))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
