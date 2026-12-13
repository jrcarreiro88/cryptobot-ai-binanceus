"""Historical backtest for the exact BTC 1m Blue Line Spot Pine strategy.

Uses public Binance.US BTCUSD 1m candles only. No API key or order endpoints.
The optional Blue Line sell is disabled, as in the user's final Pine script.
"""
from __future__ import annotations

import argparse
import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from pine_scalping_strategy import (
    ATR_LEN,
    BREAKEVEN_TARGET_FRACTION,
    EMA_FAST_LEN,
    EMA_SLOW_LEN,
    MIDLINE_LEN,
    RSI_LEN,
    STOP_ATR_MULTIPLIER,
    TARGET_ATR_MULTIPLIER,
    USE_MIDLINE_EXIT,
    VOLUME_MULTIPLIER,
    VOLUME_WINDOW,
    _indicators,
)

BASE = "https://api.binance.us"
INTERVAL = "1m"
INTERVAL_MS = 60_000
INITIAL_CAPITAL = 20.0
POSITION_PERCENT = 0.95
DEFAULT_FEE = 0.0002
DEFAULT_SLIPPAGE = 0.0005
MIN_READY = max(MIDLINE_LEN, VOLUME_WINDOW, ATR_LEN + 1, RSI_LEN + 1, EMA_SLOW_LEN + 1)


def fetch_history(days: int, symbol: str = "BTCUSD") -> list[list[Any]]:
    """Download completed 1m candles in Binance.US API-sized pages."""
    end = int(time.time() * 1000)
    start = end - days * 86_400_000
    cursor = start
    rows: list[list[Any]] = []

    while cursor < end:
        response = requests.get(
            BASE + "/api/v3/klines",
            params={
                "symbol": symbol,
                "interval": INTERVAL,
                "startTime": cursor,
                "endTime": end,
                "limit": 1000,
            },
            timeout=30,
        )
        response.raise_for_status()
        batch = response.json()
        if not batch:
            break

        rows.extend([
            [int(row[0]), float(row[1]), float(row[2]), float(row[3]),
             float(row[4]), float(row[5])]
            for row in batch
        ])
        next_cursor = int(batch[-1][0]) + INTERVAL_MS
        if next_cursor <= cursor:
            raise RuntimeError("Paginação do histórico não avançou.")
        cursor = next_cursor
        if len(batch) < 1000:
            break
        time.sleep(0.08)

    # Do not use a candle that was still open when the history request completed.
    return [row for row in rows if row[0] + INTERVAL_MS <= end]


def _signal_at(candles: list[list[Any]], indicators: dict[str, list[Any]], index: int) -> dict[str, Any] | None:
    """Return the exact Pine BUY plan for one closed bar, or None."""
    if index < MIN_READY - 1 or index <= 0:
        return None

    required = ("ema_fast", "ema_slow", "rsi", "volume_average", "atr", "mid_line")
    if any(indicators[name][index] is None for name in required):
        return None

    previous = index - 1
    fast = float(indicators["ema_fast"][index])
    slow = float(indicators["ema_slow"][index])
    previous_fast = float(indicators["ema_fast"][previous])
    previous_slow = float(indicators["ema_slow"][previous])
    close = float(indicators["close"][index])
    previous_close = float(indicators["close"][previous])
    mid_line = float(indicators["mid_line"][index])
    previous_mid_line = float(indicators["mid_line"][previous])
    rsi = float(indicators["rsi"][index])
    volume = float(indicators["volume"][index])
    volume_average = float(indicators["volume_average"][index])
    atr = float(indicators["atr"][index])

    ema_cross = fast > slow and previous_fast <= previous_slow and close > mid_line
    mid_cross = close > mid_line and previous_close <= previous_mid_line and fast > slow
    long_condition = (
        (ema_cross or mid_cross)
        and 50.0 < rsi < 70.0
        and volume > volume_average * VOLUME_MULTIPLIER
    )
    if not long_condition:
        return None

    stop = close - atr * STOP_ATR_MULTIPLIER
    target = close + atr * TARGET_ATR_MULTIPLIER
    return {
        "signal_bar": index,
        "signal_time": int(candles[index][0]),
        "reference_entry": close,
        "stop": stop,
        "target": target,
        "breakeven_trigger": close + (target - close) * BREAKEVEN_TARGET_FRACTION,
        "atr": atr,
        "mid_line": mid_line,
        "setup_type": "EMA_CROSS" if ema_cross else "BLUE_LINE_CROSS",
    }


def _summary(trades: list[dict[str, Any]], initial_capital: float, ending_equity: float) -> dict[str, Any]:
    pnls = [float(trade["net_pnl"]) for trade in trades]
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))

    equity = initial_capital
    peak = initial_capital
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
        "gross_profit_usd": gross_profit,
        "gross_loss_usd": gross_loss,
        "fees_usd": sum(float(trade["entry_fee"]) + float(trade["exit_fee"]) for trade in trades),
    }


def run_backtest(
    candles: list[list[Any]],
    fee_rate: float = DEFAULT_FEE,
    slippage: float = DEFAULT_SLIPPAGE,
    initial_capital: float = INITIAL_CAPITAL,
    position_percent: float = POSITION_PERCENT,
    start_index: int = 0,
    end_index: int | None = None,
    indicators: dict[str, list[Any]] | None = None,
) -> dict[str, Any]:
    """Simulate one independent test window using 95% equity and the supplied rules.

    Entry is filled at the next 1m open. OCO stop/target are assumed active after
    the market buy is filled. If stop and target are both touched in one candle,
    the stop is filled first. Breakeven, detected on a completed candle, applies
    from the following candle. The optional Blue Line sell is disabled.
    """
    if not candles:
        return _summary([], initial_capital, initial_capital)
    if USE_MIDLINE_EXIT:
        raise RuntimeError("Este backtest foi feito para o Pine final com useMidExit=false.")

    end = min(len(candles), end_index if end_index is not None else len(candles))
    start = max(start_index, MIN_READY - 1)
    indicators = indicators if indicators is not None else _indicators(candles)

    equity = float(initial_capital)
    trades: list[dict[str, Any]] = []
    position: dict[str, Any] | None = None
    pending_plan: dict[str, Any] | None = None

    for index in range(start, end):
        candle = candles[index]
        open_price = float(candle[1])
        high = float(candle[2])
        low = float(candle[3])
        close = float(candle[4])

        # Pine's strategy.entry fills on the next bar. The live bot also uses a
        # market buy after the signal candle closes.
        if pending_plan is not None:
            fill_price = open_price * (1.0 + slippage)
            notional = equity * position_percent
            if notional > 0 and fill_price > 0:
                quantity = notional / fill_price
                position = {
                    **pending_plan,
                    "entry": fill_price,
                    "quantity": quantity,
                    "notional": notional,
                    "entry_fee": notional * fee_rate,
                    "entry_index": index,
                    "breakeven_active": False,
                    "current_stop": float(pending_plan["stop"]),
                }
            pending_plan = None

        # Exchange-hosted OCO management: stop and target remain active until
        # one side is filled. Same-candle ambiguity resolves conservatively.
        if position is not None:
            stop = float(position["current_stop"])
            target = float(position["target"])
            exit_price: float | None = None
            exit_reason: str | None = None

            if open_price <= stop:
                exit_price = open_price * (1.0 - slippage)
                exit_reason = "STOP_GAP"
            elif open_price >= target:
                exit_price = open_price * (1.0 - slippage)
                exit_reason = "TARGET_GAP"
            elif low <= stop and high >= target:
                exit_price = stop * (1.0 - slippage)
                exit_reason = "BOTH_TOUCHED_STOP_FIRST"
            elif low <= stop:
                exit_price = stop * (1.0 - slippage)
                exit_reason = "BREAKEVEN" if position["breakeven_active"] else "STOP"
            elif high >= target:
                exit_price = target * (1.0 - slippage)
                exit_reason = "TARGET"

            if exit_price is not None:
                quantity = float(position["quantity"])
                exit_quote = exit_price * quantity
                exit_fee = exit_quote * fee_rate
                gross_pnl = (exit_price - float(position["entry"])) * quantity
                net_pnl = gross_pnl - float(position["entry_fee"]) - exit_fee
                equity += net_pnl
                trades.append({
                    **position,
                    "exit_time": datetime.fromtimestamp(candle[0] / 1000, tz=timezone.utc).isoformat(),
                    "exit_price": exit_price,
                    "exit_reason": exit_reason,
                    "gross_pnl": gross_pnl,
                    "exit_fee": exit_fee,
                    "net_pnl": net_pnl,
                    "equity_after": equity,
                })
                position = None
            else:
                # Pine checks high >= trailAct at bar close. The breakeven stop
                # therefore protects from the next completed-bar evaluation.
                if high >= float(position["breakeven_trigger"]) and not position["breakeven_active"]:
                    position["current_stop"] = float(position["reference_entry"])
                    position["breakeven_active"] = True

        # No stacking: the selected strategy opens only while flat.
        if position is None and pending_plan is None and index + 1 < end:
            pending_plan = _signal_at(candles, indicators, index)

    # Close any position at the end of the independently tested window.
    if position is not None:
        last = candles[end - 1]
        exit_price = float(last[4]) * (1.0 - slippage)
        quantity = float(position["quantity"])
        exit_quote = exit_price * quantity
        exit_fee = exit_quote * fee_rate
        gross_pnl = (exit_price - float(position["entry"])) * quantity
        net_pnl = gross_pnl - float(position["entry_fee"]) - exit_fee
        equity += net_pnl
        trades.append({
            **position,
            "exit_time": datetime.fromtimestamp(last[0] / 1000, tz=timezone.utc).isoformat(),
            "exit_price": exit_price,
            "exit_reason": "END_OF_WINDOW",
            "gross_pnl": gross_pnl,
            "exit_fee": exit_fee,
            "net_pnl": net_pnl,
            "equity_after": equity,
        })

    result = _summary(trades, initial_capital, equity)
    result["assumptions"] = {
        "symbol": "BTCUSD",
        "interval": "1m",
        "entry_fill": "next 1m candle open plus slippage",
        "initial_capital_usd": initial_capital,
        "position_percent_of_equity": position_percent * 100.0,
        "commission_per_side": fee_rate,
        "slippage_per_side": slippage,
        "stop_atr": STOP_ATR_MULTIPLIER,
        "target_atr": TARGET_ATR_MULTIPLIER,
        "breakeven_at_target_fraction": BREAKEVEN_TARGET_FRACTION,
        "use_midline_exit": False,
        "same_candle_stop_target": "stop first",
        "midline_length": MIDLINE_LEN,
    }
    result["trade_log"] = trades
    return result


def walk_forward_report(
    candles: list[list[Any]],
    periods: int = 5,
    holdout_fraction: float = 0.20,
    fee_rate: float = DEFAULT_FEE,
    slippage: float = DEFAULT_SLIPPAGE,
) -> dict[str, Any]:
    """Five chronological walk-forward windows followed by a separate final holdout."""
    indicators = _indicators(candles)
    start = MIN_READY - 1
    usable = len(candles) - start
    development_length = int(usable * (1.0 - holdout_fraction))
    development_end = start + development_length
    period_length = max(1, development_length // periods)

    windows = []
    for period in range(periods):
        window_start = start + period * period_length
        window_end = development_end if period == periods - 1 else min(development_end, window_start + period_length)
        summary = run_backtest(
            candles, fee_rate, slippage, start_index=window_start,
            end_index=window_end, indicators=indicators,
        )
        windows.append({
            "period": period + 1,
            "start": datetime.fromtimestamp(candles[window_start][0] / 1000, tz=timezone.utc).date().isoformat(),
            "end": datetime.fromtimestamp(candles[window_end - 1][0] / 1000, tz=timezone.utc).date().isoformat(),
            **{key: value for key, value in summary.items() if key != "trade_log"},
        })

    holdout = run_backtest(
        candles, fee_rate, slippage,
        start_index=development_end, end_index=len(candles), indicators=indicators,
    )
    positive_periods = sum(1 for item in windows if item["net_pnl_usd"] > 0)
    return {
        "walk_forward_periods": periods,
        "development_positive_periods": positive_periods,
        "development_consistency": positive_periods / periods if periods else 0.0,
        "development_windows": windows,
        "final_holdout": {key: value for key, value in holdout.items() if key != "trade_log"},
        "holdout_is_separate": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--fee", type=float, default=DEFAULT_FEE, help="fee per side; default 0.02 percent")
    parser.add_argument("--slippage-bps", type=float, default=5.0)
    parser.add_argument("--initial-capital", type=float, default=INITIAL_CAPITAL)
    parser.add_argument("--position-percent", type=float, default=POSITION_PERCENT)
    parser.add_argument("--out", default="backtest-results")
    args = parser.parse_args()

    candles = fetch_history(args.days)
    if len(candles) < MIN_READY + 2:
        raise RuntimeError(f"Histórico insuficiente: apenas {len(candles)} candles de 1m fechados.")

    fee_rate = args.fee
    slippage = args.slippage_bps / 10_000.0
    overall = run_backtest(
        candles, fee_rate, slippage, args.initial_capital, args.position_percent
    )
    walk_forward = walk_forward_report(
        candles, periods=5, holdout_fraction=0.20,
        fee_rate=fee_rate, slippage=slippage,
    )
    output = {
        "period_days_requested": args.days,
        "candles_closed": len(candles),
        "from": datetime.fromtimestamp(candles[0][0] / 1000, tz=timezone.utc).isoformat(),
        "to": datetime.fromtimestamp(candles[-1][0] / 1000, tz=timezone.utc).isoformat(),
        "overall": {key: value for key, value in overall.items() if key != "trade_log"},
        "walk_forward": walk_forward,
    }

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.json").write_text(json.dumps(output, indent=2, allow_nan=False))
    with (out_dir / "trades.csv").open("w", newline="") as handle:
        trades = overall["trade_log"]
        if trades:
            writer = csv.DictWriter(handle, fieldnames=trades[0].keys())
            writer.writeheader()
            writer.writerows(trades)

    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
