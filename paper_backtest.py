"""Research-only multi-timeframe PAPER backtest for neo_wilder_strategy.

Inputs are Binance-style OHLCV rows [open_time_ms, open, high, low, close, volume].
The strategy is evaluated only after each 5m candle closes. Higher-timeframe
context bars are admitted only after their own close timestamp has passed;
higher-timeframe cutoffs are indexed with binary search to keep long replays bounded.
Entries fill at the next 5m open; fees and adverse slippage are charged per side.
Walk-forward periods start flat; the final holdout is a separate chronological window.
This module never connects to an exchange or submits orders.
"""
from __future__ import annotations

import argparse
import csv
import json
import time
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests


FIVE_MINUTES_MS = 5 * 60 * 1000
FIFTEEN_MINUTES_MS = 15 * 60 * 1000
ONE_DAY_MS = 24 * 60 * 60 * 1000


def _completed_by(candles: list[list[Any]], interval_ms: int, cutoff_ms: int) -> list[list[Any]]:
    """Return only bars whose scheduled close is at or before cutoff_ms."""
    return [bar for bar in candles if int(bar[0]) + interval_ms <= cutoff_ms]


def _completed_count(open_times: list[int], interval_ms: int, cutoff_ms: int) -> int:
    """Count completed higher-timeframe bars with O(log n) lookup on sorted timestamps."""
    return bisect_right(open_times, cutoff_ms - interval_ms)


def _summary(trades: list[dict[str, Any]], initial_capital: float, ending_equity: float) -> dict[str, Any]:
    pnls = [float(trade["net_pnl"]) for trade in trades]
    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    equity = float(initial_capital)
    peak = equity
    max_drawdown = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)

    # Keep setup-level statistics separate so weak entry families are visible.
    setup_groups: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        setup = str(trade.get("setup_type") or "UNKNOWN")
        setup_groups.setdefault(setup, []).append(trade)

    setup_breakdown: dict[str, dict[str, Any]] = {}
    for setup, setup_trades in sorted(setup_groups.items()):
        setup_pnls = [float(trade["net_pnl"]) for trade in setup_trades]
        setup_wins = [value for value in setup_pnls if value > 0]
        setup_losses = [value for value in setup_pnls if value < 0]
        gross_setup_profit = sum(setup_wins)
        gross_setup_loss = abs(sum(setup_losses))
        exit_reasons: dict[str, int] = {}
        for trade in setup_trades:
            reason = str(trade.get("exit_reason") or "UNKNOWN")
            exit_reasons[reason] = exit_reasons.get(reason, 0) + 1
        setup_breakdown[setup] = {
            "trades": len(setup_trades),
            "wins": len(setup_wins),
            "losses": len(setup_losses),
            "win_rate": len(setup_wins) / len(setup_trades),
            "net_pnl_usd": sum(setup_pnls),
            "profit_factor": (
                gross_setup_profit / gross_setup_loss
                if gross_setup_loss
                else (None if not gross_setup_profit else "INFINITY")
            ),
            "fees_usd": sum(
                float(trade.get("entry_fee", 0.0))
                + float(trade.get("exit_fee", 0.0))
                for trade in setup_trades
            ),
            "exit_reasons": exit_reasons,
        }

    return {
        "trades": len(trades),
        "weak_sample": len(trades) < 30,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / len(trades) if trades else 0.0,
        "net_pnl_usd": sum(pnls),
        "ending_equity_usd": ending_equity,
        "return_percent": (ending_equity / initial_capital - 1.0) * 100.0 if initial_capital else 0.0,
        "profit_factor": gross_profit / gross_loss if gross_loss else (None if not gross_profit else "INFINITY"),
        "max_drawdown_usd": max_drawdown,
        "max_drawdown_percent": max_drawdown / peak * 100.0 if peak else 0.0,
        "fees_usd": sum(float(t["entry_fee"]) + float(t["exit_fee"]) for t in trades),
        "setup_breakdown": setup_breakdown,
    }


def run_backtest(
    candles_5m: list[list[Any]],
    candles_15m: list[list[Any]],
    candles_1d: list[list[Any]],
    *,
    fee_rate: float = 0.0002,
    slippage: float = 0.0005,
    initial_capital: float = 10000.0,
    position_fraction: float = 0.95,
    analyzer: Callable[..., dict[str, Any]] | None = None,
    start_index: int = 0,
    end_index: int | None = None,
) -> dict[str, Any]:
    """Replay a long-only spot strategy with no look-ahead and next-bar fills.

    The default analyzer is neo_wilder_strategy.analyze. A custom analyzer can
    be supplied for deterministic tests. Only BUY opens a position; SELL is
    never interpreted as a short entry. An open position exits by stop/target
    or is marked to market at the final completed 5m close.
    """
    if fee_rate < 0 or slippage < 0 or slippage >= 1:
        raise ValueError("fee_rate and slippage must be non-negative; slippage must be below 1.")
    if initial_capital <= 0:
        raise ValueError("initial_capital must be positive.")
    if not 0 < position_fraction <= 1:
        raise ValueError("position_fraction must be in (0, 1].")
    if analyzer is None:
        from neo_wilder_strategy import analyze as analyzer
    window_start = max(0, int(start_index))
    window_end = min(len(candles_5m), int(end_index) if end_index is not None else len(candles_5m))
    if window_start < 0 or window_end <= window_start:
        return _summary([], initial_capital, initial_capital) | {
            "trade_log": [], "assumptions": {"entry_fill": "next 5m open plus slippage"}
        }

    open_times_15m = [int(bar[0]) for bar in candles_15m]
    open_times_1d = [int(bar[0]) for bar in candles_1d]
    equity = float(initial_capital)
    equity_peak = equity
    max_drawdown_usd = 0.0
    max_drawdown_peak_usd = equity
    trades: list[dict[str, Any]] = []
    position: dict[str, Any] | None = None
    pending_plan: dict[str, Any] | None = None

    for index in range(window_start, window_end):
        candle = candles_5m[index]
        open_time = int(candle[0])
        decision_time = open_time + FIVE_MINUTES_MS
        open_price, high, low, close = (float(candle[i]) for i in (1, 2, 3, 4))
        exited_this_bar = False

        # A signal from the previous completed bar fills at this bar's open.
        # Match paper_engine.py: cancel if the adverse next-open fill has already
        # crossed the planned stop or target. Do not re-analyze/re-enter this bar.
        entry_cancelled_this_bar = False
        if pending_plan is not None:
            fill_price = open_price * (1.0 + slippage)
            planned_stop = float(pending_plan["stop_price"])
            planned_target = float(pending_plan["target_price"])
            if not (planned_stop < fill_price < planned_target):
                entry_cancelled_this_bar = True
            else:
                # Reserve the entry fee inside the selected equity fraction.
                position_budget = equity * position_fraction
                notional = position_budget / (1.0 + fee_rate)
                entry_fee = min(notional * fee_rate, max(0.0, position_budget - notional))
                if fill_price > 0 and notional > 0:
                    quantity = notional / fill_price
                    position = {
                        "signal_time_ms": int(pending_plan["signal_time_ms"]),
                        "entry_time_ms": open_time,
                        "entry_price": fill_price,
                        "quantity": quantity,
                        "notional": notional,
                        "entry_fee": entry_fee,
                        "stop_price": planned_stop,
                        "target_price": planned_target,
                        "setup_type": str(pending_plan.get("setup_type", "MULTI_TIMEFRAME")),
                    }
            pending_plan = None

        if position is not None:
            stop = float(position["stop_price"])
            target = float(position["target_price"])
            exit_reference: float | None = None
            exit_reason: str | None = None
            if open_price <= stop:
                exit_reference, exit_reason = open_price, "STOP_GAP"
            elif open_price >= target:
                exit_reference, exit_reason = open_price, "TARGET_GAP"
            elif low <= stop and high >= target:
                exit_reference, exit_reason = stop, "BOTH_TOUCHED_STOP_FIRST"
            elif low <= stop:
                exit_reference, exit_reason = stop, "STOP"
            elif high >= target:
                exit_reference, exit_reason = target, "TARGET"

            # Mark the open position at its adverse intrabar price. If a stop/target
            # is touched, use the modeled exit reference so drawdown matches execution.
            mark_reference = exit_reference if exit_reference is not None else low
            mark_price = mark_reference * (1.0 - slippage)
            mark_exit_fee = mark_price * float(position["quantity"]) * fee_rate
            mark_equity = (
                equity - float(position["entry_fee"])
                + (mark_price - float(position["entry_price"])) * float(position["quantity"])
                - mark_exit_fee
            )
            equity_peak = max(equity_peak, mark_equity)
            current_drawdown = max(0.0, equity_peak - mark_equity)
            if current_drawdown > max_drawdown_usd:
                max_drawdown_usd = current_drawdown
                max_drawdown_peak_usd = equity_peak

            if exit_reference is not None:
                exit_price = exit_reference * (1.0 - slippage)
                exit_quote = exit_price * float(position["quantity"])
                exit_fee = exit_quote * fee_rate
                gross_pnl = (exit_price - float(position["entry_price"])) * float(position["quantity"])
                net_pnl = gross_pnl - float(position["entry_fee"]) - exit_fee
                equity += net_pnl
                trades.append({
                    **position,
                    "exit_time_ms": open_time,
                    "exit_price": exit_price,
                    "exit_reason": exit_reason,
                    "gross_pnl": gross_pnl,
                    "exit_fee": exit_fee,
                    "net_pnl": net_pnl,
                    "equity_after": equity,
                })
                position = None
                exited_this_bar = True

        # Do not re-enter on the same candle that closed a position.
        if position is None and pending_plan is None and not exited_this_bar and not entry_cancelled_this_bar and index + 1 < window_end:
            # The strategy only needs the current session plus bounded structure/ATR history.
            # Pass rolling windows to avoid copying months of history on every 5m decision.
            closed_5m = candles_5m[max(0, index + 1 - 288):index + 1]
            count_15m = _completed_count(open_times_15m, FIFTEEN_MINUTES_MS, decision_time)
            count_1d = _completed_count(open_times_1d, ONE_DAY_MS, decision_time)
            closed_15m = candles_15m[max(0, count_15m - 96):count_15m]
            closed_1d = candles_1d[max(0, count_1d - 100):count_1d]
            signal = analyzer(closed_5m, closed_15m, closed_1d)
            if isinstance(signal, dict) and signal.get("signal") == "BUY":
                reference = float(signal.get("entry_price", close))
                stop = signal.get("stop_price")
                target = signal.get("target_price")
                if stop is not None and target is not None:
                    stop, target = float(stop), float(target)
                    if 0 < stop < reference < target:
                        pending_plan = {
                            "signal_time_ms": open_time,
                            "stop_price": stop,
                            "target_price": target,
                            "setup_type": signal.get("setup_type", "MULTI_TIMEFRAME"),
                        }

    # Close any remaining position conservatively at the last completed close.
    if position is not None:
        last = candles_5m[window_end - 1]
        exit_price = float(last[4]) * (1.0 - slippage)
        exit_quote = exit_price * float(position["quantity"])
        exit_fee = exit_quote * fee_rate
        gross_pnl = (exit_price - float(position["entry_price"])) * float(position["quantity"])
        net_pnl = gross_pnl - float(position["entry_fee"]) - exit_fee
        equity += net_pnl
        trades.append({
            **position,
            "exit_time_ms": int(last[0]) + FIVE_MINUTES_MS,
            "exit_price": exit_price,
            "exit_reason": "END_OF_WINDOW",
            "gross_pnl": gross_pnl,
            "exit_fee": exit_fee,
            "net_pnl": net_pnl,
            "equity_after": equity,
        })

    equity_peak = max(equity_peak, equity)
    final_drawdown = max(0.0, equity_peak - equity)
    if final_drawdown > max_drawdown_usd:
        max_drawdown_usd = final_drawdown
        max_drawdown_peak_usd = equity_peak
    result = _summary(trades, initial_capital, equity)
    result["max_drawdown_usd"] = max_drawdown_usd
    result["max_drawdown_percent"] = (
        max_drawdown_usd / max_drawdown_peak_usd * 100.0
        if max_drawdown_peak_usd else 0.0
    )
    result["drawdown_basis"] = "realized equity plus adverse intrabar mark-to-market while positions are open"
    result["trade_log"] = trades
    result["assumptions"] = {
        "symbol": "BTCUSD",
        "strategy": "neo_wilder_strategy.analyze",
        "timeframes": ["5m", "15m", "1d"],
        "entry_fill": "next 5m candle open plus adverse slippage",
        "exit_fill": "stop/target level or gap open, less adverse slippage",
        "commission_per_side": fee_rate,
        "slippage_per_side": slippage,
        "position_fraction_of_equity": position_fraction,
        "spot_only": True,
        "short_entries": False,
        "same_candle_stop_target": "stop first",
        "higher_timeframes": "only bars closed by the 5m decision timestamp",
        "entry_budget_includes_fee": True,
        "drawdown_basis": "realized equity plus adverse intrabar mark-to-market while positions are open",
    }
    return result


def walk_forward_report(
    candles_5m: list[list[Any]],
    candles_15m: list[list[Any]],
    candles_1d: list[list[Any]],
    *,
    periods: int = 5,
    holdout_fraction: float = 0.20,
    fee_rate: float = 0.0002,
    slippage: float = 0.0005,
    initial_capital: float = 10000.0,
    position_fraction: float = 0.95,
    analyzer: Callable[..., dict[str, Any]] | None = None,
    evaluation_start_index: int = 0,
) -> dict[str, Any]:
    """Evaluate sequential development windows and one untouched final time slice.

    Each window starts flat with the same initial capital, while indicators and
    higher-timeframe context may use only candles closed before each decision.
    No trades or positions are carried from one window into another.
    """
    if periods < 1:
        raise ValueError("periods must be at least 1.")
    if not 0 < holdout_fraction < 1:
        raise ValueError("holdout_fraction must be between 0 and 1.")
    evaluation_start = int(evaluation_start_index)
    if evaluation_start < 0 or evaluation_start >= len(candles_5m) - 1:
        raise ValueError("evaluation_start_index must leave at least two evaluation candles.")
    evaluation_count = len(candles_5m) - evaluation_start
    if evaluation_count < periods + 2:
        raise ValueError("Not enough evaluation candles for the requested windows and holdout.")

    development_count = int(evaluation_count * (1.0 - holdout_fraction))
    development_end = evaluation_start + development_count
    period_length = development_count // periods
    if period_length < 1 or development_end >= len(candles_5m):
        raise ValueError("Not enough candles for non-empty development and holdout windows.")

    windows = []
    for period in range(periods):
        window_start = evaluation_start + period * period_length
        window_end = development_end if period == periods - 1 else evaluation_start + (period + 1) * period_length
        summary = run_backtest(
            candles_5m, candles_15m, candles_1d,
            fee_rate=fee_rate, slippage=slippage,
            initial_capital=initial_capital,
            position_fraction=position_fraction,
            analyzer=analyzer,
            start_index=window_start,
            end_index=window_end,
        )
        windows.append({
            "period": period + 1,
            "start_index": window_start,
            "end_index": window_end,
            "start_time_ms": int(candles_5m[window_start][0]),
            "end_time_ms": int(candles_5m[window_end - 1][0]) + FIVE_MINUTES_MS,
            **{key: value for key, value in summary.items() if key != "trade_log"},
        })

    holdout = run_backtest(
        candles_5m, candles_15m, candles_1d,
        fee_rate=fee_rate, slippage=slippage,
        initial_capital=initial_capital,
        position_fraction=position_fraction,
        analyzer=analyzer,
        start_index=development_end,
        end_index=len(candles_5m),
    )
    positive_periods = sum(1 for item in windows if item["net_pnl_usd"] > 0)
    return {
        "evaluation_start_index": evaluation_start,
        "walk_forward_periods": periods,
        "development_positive_periods": positive_periods,
        "development_consistency": positive_periods / periods,
        "development_windows": windows,
        "final_holdout": {
            "start_index": development_end,
            "end_index": len(candles_5m),
            "start_time_ms": int(candles_5m[development_end][0]),
            "end_time_ms": int(candles_5m[-1][0]) + FIVE_MINUTES_MS,
            **{key: value for key, value in holdout.items() if key != "trade_log"},
        },
        "holdout_is_separate": True,
    }


def fetch_history(interval: str, days: int, symbol: str = "BTCUSD") -> list[list[Any]]:
    """Download Binance.US public OHLCV and discard the still-forming final bar."""
    interval_ms = {
        "5m": FIVE_MINUTES_MS,
        "15m": FIFTEEN_MINUTES_MS,
        "1d": ONE_DAY_MS,
    }.get(interval)
    if interval_ms is None:
        raise ValueError("Supported intervals are 5m, 15m and 1d.")
    if days < 1:
        raise ValueError("days must be at least 1.")

    end_ms = int(time.time() * 1000)
    cursor = end_ms - days * ONE_DAY_MS
    rows: list[list[Any]] = []
    url = "https://api.binance.us/api/v3/klines"
    while cursor < end_ms:
        response = requests.get(
            url,
            params={
                "symbol": symbol,
                "interval": interval,
                "startTime": cursor,
                "endTime": end_ms,
                "limit": 1000,
            },
            timeout=30,
        )
        response.raise_for_status()
        batch = response.json()
        if not batch:
            break
        rows.extend([
            [
                int(row[0]), float(row[1]), float(row[2]),
                float(row[3]), float(row[4]), float(row[5]),
            ]
            for row in batch
        ])
        next_cursor = int(batch[-1][0]) + interval_ms
        if next_cursor <= cursor:
            raise RuntimeError("Binance.US history pagination did not advance.")
        cursor = next_cursor
        if len(batch) < 1000:
            break
        time.sleep(0.08)

    unique = {int(row[0]): row for row in rows if int(row[0]) + interval_ms <= end_ms}
    return [unique[key] for key in sorted(unique)]


def fetch_multi_timeframe_history(
    days: int, symbol: str = "BTCUSD", *, warmup_days: int = 60
) -> dict[str, list[list[Any]]]:
    """Fetch evaluation history plus prior context; warmup is never scored as trades."""
    if warmup_days < 51:
        raise ValueError("warmup_days must be at least 51 to support the daily SMA50 context.")
    fetch_days = days + warmup_days
    return {
        interval: fetch_history(interval, fetch_days, symbol)
        for interval in ("5m", "15m", "1d")
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-timeframe BTC/USD PAPER backtest")
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--symbol", default="BTCUSD")
    parser.add_argument("--fee", type=float, default=0.0002, help="commission per side; default 0.02 percent")
    parser.add_argument("--slippage-bps", type=float, default=5.0, help="adverse slippage per side in basis points")
    parser.add_argument("--initial-capital", type=float, default=10000.0)
    parser.add_argument("--position-fraction", type=float, default=0.95)
    parser.add_argument("--out", default="paper-backtest-results")
    args = parser.parse_args()

    warmup_days = 60
    market = fetch_multi_timeframe_history(
        args.days, args.symbol.upper(), warmup_days=warmup_days
    )
    candles_5m, candles_15m, candles_1d = market["5m"], market["15m"], market["1d"]
    evaluation_cutoff_ms = int(time.time() * 1000) - args.days * ONE_DAY_MS
    evaluation_start_index = bisect_right(
        [int(row[0]) for row in candles_5m], evaluation_cutoff_ms - 1
    )
    if (
        len(candles_5m) - evaluation_start_index < 30
        or len(candles_15m) < 40
        or len(candles_1d) < 51
    ):
        raise RuntimeError(
            "Insufficient closed-candle history after warmup: "
            f"5m_eval={len(candles_5m) - evaluation_start_index}, "
            f"15m_total={len(candles_15m)}, 1d_total={len(candles_1d)}."
        )

    slippage = args.slippage_bps / 10000.0
    overall = run_backtest(
        candles_5m, candles_15m, candles_1d,
        start_index=evaluation_start_index,
        fee_rate=args.fee, slippage=slippage,
        initial_capital=args.initial_capital,
        position_fraction=args.position_fraction,
    )
    walk_forward = walk_forward_report(
        candles_5m, candles_15m, candles_1d,
        periods=5, holdout_fraction=0.20,
        fee_rate=args.fee, slippage=slippage,
        initial_capital=args.initial_capital,
        position_fraction=args.position_fraction,
        evaluation_start_index=evaluation_start_index,
    )
    output = {
        "symbol": args.symbol.upper(),
        "period_days_requested": args.days,
        "warmup_days": warmup_days,
        "evaluation_start_index": evaluation_start_index,
        "evaluation_start_time": datetime.fromtimestamp(candles_5m[evaluation_start_index][0] / 1000, tz=timezone.utc).isoformat(),
        "candles_closed": {key: len(value) for key, value in market.items()},
        "history_from": datetime.fromtimestamp(candles_5m[0][0] / 1000, tz=timezone.utc).isoformat(),
        "from": datetime.fromtimestamp(candles_5m[evaluation_start_index][0] / 1000, tz=timezone.utc).isoformat(),
        "to": datetime.fromtimestamp(candles_5m[-1][0] / 1000, tz=timezone.utc).isoformat(),
        "overall": {key: value for key, value in overall.items() if key != "trade_log"},
        "walk_forward": walk_forward,
    }
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(json.dumps(output, indent=2, allow_nan=False))
    trades = overall["trade_log"]
    if trades:
        with (out_dir / "trades.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(trades[0].keys()))
            writer.writeheader()
            writer.writerows(trades)
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
