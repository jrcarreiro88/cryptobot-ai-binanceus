"""Research-only multi-timeframe PAPER backtest for neo_wilder_strategy.

Inputs are Binance-style OHLCV rows [open_time_ms, open, high, low, close, volume].
The strategy is evaluated only after each 5m candle closes. Higher-timeframe
context bars are admitted only after their own close timestamp has passed.
Entries fill at the next 5m open; fees and adverse slippage are charged per side.
This module never connects to an exchange or submits orders.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable


FIVE_MINUTES_MS = 5 * 60 * 1000
FIFTEEN_MINUTES_MS = 15 * 60 * 1000
ONE_DAY_MS = 24 * 60 * 60 * 1000


def _completed_by(candles: list[list[Any]], interval_ms: int, cutoff_ms: int) -> list[list[Any]]:
    """Return only bars whose scheduled close is at or before cutoff_ms."""
    return [bar for bar in candles if int(bar[0]) + interval_ms <= cutoff_ms]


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
    return {
        "trades": len(trades),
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
    }


def run_backtest(
    candles_5m: list[list[Any]],
    candles_15m: list[list[Any]],
    candles_1d: list[list[Any]],
    *,
    fee_rate: float = 0.0002,
    slippage: float = 0.0005,
    initial_capital: float = 1000.0,
    position_fraction: float = 0.95,
    analyzer: Callable[..., dict[str, Any]] | None = None,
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
    if not candles_5m:
        return _summary([], initial_capital, initial_capital) | {
            "trade_log": [], "assumptions": {"entry_fill": "next 5m open plus slippage"}
        }

    equity = float(initial_capital)
    trades: list[dict[str, Any]] = []
    position: dict[str, Any] | None = None
    pending_plan: dict[str, Any] | None = None

    for index, candle in enumerate(candles_5m):
        open_time = int(candle[0])
        decision_time = open_time + FIVE_MINUTES_MS
        open_price, high, low, close = (float(candle[i]) for i in (1, 2, 3, 4))
        exited_this_bar = False

        # A signal from the previous completed bar fills at this bar's open.
        if pending_plan is not None:
            fill_price = open_price * (1.0 + slippage)
            notional = equity * position_fraction
            if fill_price > 0 and notional > 0:
                quantity = notional / fill_price
                position = {
                    "signal_time_ms": int(pending_plan["signal_time_ms"]),
                    "entry_time_ms": open_time,
                    "entry_price": fill_price,
                    "quantity": quantity,
                    "notional": notional,
                    "entry_fee": notional * fee_rate,
                    "stop_price": float(pending_plan["stop_price"]),
                    "target_price": float(pending_plan["target_price"]),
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
        if position is None and pending_plan is None and not exited_this_bar and index + 1 < len(candles_5m):
            closed_5m = _completed_by(candles_5m[:index + 1], FIVE_MINUTES_MS, decision_time)
            closed_15m = _completed_by(candles_15m, FIFTEEN_MINUTES_MS, decision_time)
            closed_1d = _completed_by(candles_1d, ONE_DAY_MS, decision_time)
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
        last = candles_5m[-1]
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

    result = _summary(trades, initial_capital, equity)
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
    }
    return result
