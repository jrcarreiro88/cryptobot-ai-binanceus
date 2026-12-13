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
from pine_trend_cont_strategy import STRATEGY_ID as TREND_CONT_STRATEGY, signal_at as trend_cont_signal_at
from pine_trend_cont_guarded_strategy import STRATEGY_ID as GUARDED_STRATEGY, signal_at as guarded_signal_at

BASE = "https://api.binance.us"
INTERVAL = "1m"
INTERVAL_MS = 60_000
INTERVALS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000}
ROUND_TRIP_COST_BPS = 14.0
EXIT_VARIANTS = {
    "Baseline": {"stop_atr": 0.5, "target_atr": 1.0, "breakeven_atr": 0.5},
    "Exit A": {"stop_atr": 1.0, "target_atr": 2.0, "breakeven_atr": None},
    "Exit B": {"stop_atr": 1.2, "target_atr": 2.5, "breakeven_atr": None},
    "Exit C": {"stop_atr": 1.5, "target_atr": 3.0, "breakeven_atr": None},
}
INITIAL_CAPITAL = 20.0
POSITION_PERCENT = 0.95
DEFAULT_FEE = 0.0002
DEFAULT_SLIPPAGE = 0.0005
MIN_READY = max(MIDLINE_LEN, VOLUME_WINDOW, ATR_LEN + 1, RSI_LEN + 1, EMA_SLOW_LEN + 1)
CONTROL_STRATEGY = "PINE_BLUE_MIDLINE"


def fetch_history(days: int, symbol: str = "BTCUSD", interval: str = "1m") -> list[list[Any]]:
    """Download completed candles for a supported Binance.US timeframe."""
    if interval not in INTERVALS:
        raise ValueError(f"Timeframe não suportado: {interval}")
    interval_ms = INTERVALS[interval]
    end = int(time.time() * 1000)
    start = end - days * 86_400_000
    cursor = start
    rows: list[list[Any]] = []

    while cursor < end:
        response = requests.get(
            BASE + "/api/v3/klines",
            params={
                "symbol": symbol,
                "interval": interval,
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
        next_cursor = int(batch[-1][0]) + interval_ms
        if next_cursor <= cursor:
            raise RuntimeError("Paginação do histórico não avançou.")
        cursor = next_cursor
        if len(batch) < 1000:
            break
        time.sleep(0.08)

    # Do not use a candle that was still open when the history request completed.
    return [row for row in rows if row[0] + interval_ms <= end]



def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Datas e horários do replay precisam incluir fuso, por exemplo Z.")
    return parsed.astimezone(timezone.utc)


def fetch_history_range(
    start_utc: str,
    end_utc: str,
    symbol: str = "BTCUSD",
    warmup_bars: int = 120,
) -> tuple[list[list[Any]], int, int]:
    """Fetch a bounded closed-candle replay plus indicator warm-up history.

    start_utc is inclusive and end_utc is exclusive. No data outside the
    evaluation window is traded; warm-up candles are used only for indicators.
    """
    start_dt = _parse_utc(start_utc)
    end_dt = _parse_utc(end_utc)
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms = int(end_dt.timestamp() * 1000)
    if end_ms <= start_ms:
        raise ValueError("end-utc deve ser posterior a start-utc.")
    warmup_start_ms = max(0, start_ms - max(warmup_bars, MIN_READY + 2) * INTERVAL_MS)

    cursor = warmup_start_ms
    rows: list[list[Any]] = []
    while cursor < end_ms:
        response = requests.get(
            BASE + "/api/v3/klines",
            params={
                "symbol": symbol,
                "interval": INTERVAL,
                "startTime": cursor,
                "endTime": end_ms - 1,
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
            raise RuntimeError("Paginação do replay histórico não avançou.")
        cursor = next_cursor
        if len(batch) < 1000:
            break
        time.sleep(0.08)

    candles = sorted(
        {row[0]: row for row in rows if row[0] + INTERVAL_MS <= end_ms}.values(),
        key=lambda row: row[0],
    )
    start_index = next((i for i, row in enumerate(candles) if row[0] >= start_ms), len(candles))
    end_index = next((i for i, row in enumerate(candles) if row[0] >= end_ms), len(candles))
    if start_index < MIN_READY - 1:
        raise RuntimeError("Replay sem candles suficientes para aquecer EMA/RSI/ATR/volume.")
    if end_index <= start_index:
        raise RuntimeError("Replay não retornou candles fechados dentro do intervalo solicitado.")
    return candles, start_index, end_index

def _signal_at(
    candles: list[list[Any]],
    indicators: dict[str, list[Any]],
    index: int,
    strategy: str = CONTROL_STRATEGY,
) -> dict[str, Any] | None:
    """Return a closed-bar BUY plan for the selected isolated test strategy."""
    if strategy == TREND_CONT_STRATEGY:
        return trend_cont_signal_at(candles, indicators, index)
    if strategy == GUARDED_STRATEGY:
        return guarded_signal_at(candles, indicators, index)
    if strategy != CONTROL_STRATEGY:
        raise ValueError(f"Estratégia de backtest desconhecida: {strategy}")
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
        "average_net_pnl_per_trade_usd": sum(pnls) / len(pnls) if pnls else 0.0,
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
    strategy: str = CONTROL_STRATEGY,
    interval: str = "1m",
    exit_variant: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Simulate one independent test window using 95% equity and the supplied rules.

    Entry is filled at the next 1m open. OCO stop/target are assumed active after
    the market buy is filled. If stop and target are both touched in one candle,
    the stop is filled first. Breakeven, detected on a completed candle, applies
    from the following candle. The optional Blue Line sell is disabled.
    """
    if strategy not in (CONTROL_STRATEGY, TREND_CONT_STRATEGY, GUARDED_STRATEGY):
        raise ValueError(f"Estratégia de backtest desconhecida: {strategy}")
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
                    "mfe_atr": 0.0,
                    "exit_variant": pending_plan.get("exit_variant", "legacy"),
                }
            pending_plan = None

        # Exchange-hosted OCO management: stop and target remain active until
        # one side is filled. Same-candle ambiguity resolves conservatively.
        if position is not None:
            stop = float(position["current_stop"])
            # Conservative intrabar ordering: if the active stop is touched,
            # do not credit same-candle highs to MFE because their sequence is unknown.
            if open_price > stop and low > stop:
                atr_for_mfe = max(float(position.get("atr", 0.0)), 1e-12)
                position["mfe_atr"] = max(
                    float(position.get("mfe_atr", 0.0)),
                    max(0.0, (high - float(position["entry"])) / atr_for_mfe),
                )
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
                    "reached_05_then_failed": bool(
                        float(position.get("mfe_atr", 0.0)) >= 0.5
                        and exit_reason in {"STOP", "STOP_GAP", "BOTH_TOUCHED_STOP_FIRST", "BREAKEVEN"}
                    ),
                    "mfe_atr": float(position.get("mfe_atr", 0.0)),
                    "mfe_reached_05": float(position.get("mfe_atr", 0.0)) >= 0.5,
                    "mfe_reached_10": float(position.get("mfe_atr", 0.0)) >= 1.0,
                    "mfe_reached_20": float(position.get("mfe_atr", 0.0)) >= 2.0,
                    "mfe_reached_30": float(position.get("mfe_atr", 0.0)) >= 3.0,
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
                    # For the explicit PR73 audit, BE means zero gross P&L at
                    # the actual filled entry. Preserve legacy behavior otherwise.
                    position["current_stop"] = (
                        float(position["entry"]) / max(1.0 - slippage, 1e-12)
                        if position.get("exit_variant") != "legacy"
                        else float(position["reference_entry"])
                    )
                    position["breakeven_active"] = True

        # No stacking: the selected strategy opens only while flat.
        if position is None and pending_plan is None and index + 1 < end:
            pending_plan = _signal_at(candles, indicators, index, strategy=strategy)
            if pending_plan is not None and exit_variant is not None:
                if strategy != GUARDED_STRATEGY:
                    raise ValueError("A auditoria de saída só pode usar a entrada GUARDED congelada.")
                atr_signal = float(pending_plan["atr"])
                reference_entry = float(pending_plan["reference_entry"])
                stop_mult = float(exit_variant["stop_atr"])
                target_mult = float(exit_variant["target_atr"])
                be_mult = exit_variant.get("breakeven_atr")
                pending_plan = {
                    **pending_plan,
                    "stop": reference_entry - atr_signal * stop_mult,
                    "target": reference_entry + atr_signal * target_mult,
                    "breakeven_trigger": (
                        reference_entry + atr_signal * float(be_mult)
                        if be_mult is not None else float("inf")
                    ),
                    "exit_variant": exit_variant.get("name", "custom"),
                    "exit_stop_atr": stop_mult,
                    "exit_target_atr": target_mult,
                    "exit_breakeven_atr": be_mult,
                }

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
            "reached_05_then_failed": False,
            "mfe_atr": float(position.get("mfe_atr", 0.0)),
            "mfe_reached_05": float(position.get("mfe_atr", 0.0)) >= 0.5,
            "mfe_reached_10": float(position.get("mfe_atr", 0.0)) >= 1.0,
            "mfe_reached_20": float(position.get("mfe_atr", 0.0)) >= 2.0,
            "mfe_reached_30": float(position.get("mfe_atr", 0.0)) >= 3.0,
            "gross_pnl": gross_pnl,
            "exit_fee": exit_fee,
            "net_pnl": net_pnl,
            "equity_after": equity,
        })

    result = _summary(trades, initial_capital, equity)
    result["assumptions"] = {
        "symbol": "BTCUSD",
        "interval": interval,
        "strategy": strategy,
        "entry_fill": f"next {interval} candle open plus slippage",
        "initial_capital_usd": initial_capital,
        "position_percent_of_equity": position_percent * 100.0,
        "commission_per_side": fee_rate,
        "slippage_per_side": slippage,
        "stop_atr": (
            float(exit_variant["stop_atr"]) if exit_variant is not None else STOP_ATR_MULTIPLIER
        ),
        "target_atr": (
            float(exit_variant["target_atr"]) if exit_variant is not None else TARGET_ATR_MULTIPLIER
        ),
        "breakeven_atr": (
            exit_variant.get("breakeven_atr") if exit_variant is not None
            else STOP_ATR_MULTIPLIER * BREAKEVEN_TARGET_FRACTION
        ),
        "exit_variant": exit_variant.get("name") if exit_variant is not None else "legacy",
        "breakeven_at_target_fraction": BREAKEVEN_TARGET_FRACTION,
        "audited_breakeven_stop_offsets_exit_slippage_to_target_zero_gross": exit_variant is not None,
        "use_midline_exit": False,
        "same_candle_stop_target": "stop first",
        "midline_length": MIDLINE_LEN,
    }
    atr_values = [
        float(indicators["atr"][i]) / float(indicators["close"][i]) * 100.0
        for i in range(start, end)
        if indicators.get("atr") and indicators["atr"][i] is not None
        and indicators["close"][i] is not None and float(indicators["close"][i]) > 0
    ]
    mean_atr_percent = sum(atr_values) / len(atr_values) if atr_values else 0.0
    target_mult = (
        float(exit_variant["target_atr"]) if exit_variant is not None else TARGET_ATR_MULTIPLIER
    )
    gross_target_percent = target_mult * mean_atr_percent
    round_trip_cost_percent = (2.0 * fee_rate + 2.0 * slippage) * 100.0
    estimated_net_margin_percent = gross_target_percent - round_trip_cost_percent
    result["cost_viability"] = {
        "atr_percent_mean": mean_atr_percent,
        "target_atr_multiplier": target_mult,
        "gross_target_percent": gross_target_percent,
        "round_trip_cost_percent": round_trip_cost_percent,
        "round_trip_cost_bps": round_trip_cost_percent * 100.0,
        "estimated_net_margin_percent": estimated_net_margin_percent,
        "status": "UNVIABLE_COST_RATIO" if estimated_net_margin_percent <= 0 else "COST_RATIO_PASSES_PRELIMINARY_CHECK",
        "note": "Estimativa teórica do alvo cheio antes de probabilidade de execução; não representa expectativa realizada."
    }
    result["mfe_telemetry"] = _mfe_telemetry(trades)
    result["trade_log"] = trades
    return result



def _mfe_telemetry(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """MFE funnel per completed trade, normalized by the signal ATR."""
    total = len(trades)
    def rate(key: str) -> dict[str, Any]:
        count = sum(1 for trade in trades if bool(trade.get(key, False)))
        return {"count": count, "percent": count / total * 100.0 if total else 0.0}
    failed = sum(1 for trade in trades if bool(trade.get("reached_05_then_failed", False)))
    return {
        "completed_trades_denominator": total,
        "reached_05_atr": rate("mfe_reached_05"),
        "reached_10_atr": rate("mfe_reached_10"),
        "reached_20_atr": rate("mfe_reached_20"),
        "reached_30_atr": rate("mfe_reached_30"),
        "reached_05_then_failed": {
            "count": failed,
            "percent": failed / total * 100.0 if total else 0.0,
        },
        "mfe_atr_mean": (
            sum(float(trade.get("mfe_atr", 0.0)) for trade in trades) / total
            if total else 0.0
        ),
    }


def _without_trade_log(result: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in result.items() if key != "trade_log"}


def _acceptance_checks(
    holdout: dict[str, Any],
    control_holdout: dict[str, Any] | None = None,
) -> dict[str, Any]:
    factor = holdout.get("profit_factor")
    factor_ok = (
        factor == "INFINITY"
        or (isinstance(factor, (float, int)) and factor > 1.25)
    )
    drawdown = float(holdout.get("max_drawdown_usd", 0.0) or 0.0)
    control_drawdown = (
        float(control_holdout.get("max_drawdown_usd", 0.0) or 0.0)
        if control_holdout is not None else None
    )
    drawdown_ok = (
        control_drawdown is not None
        and drawdown <= control_drawdown * 1.20
    )
    return {
        "has_completed_trades": holdout.get("trades", 0) > 0,
        "positive_average_net_pnl": holdout.get("average_net_pnl_per_trade_usd", 0) > 0,
        "profit_factor_above_1_25": bool(holdout.get("trades", 0) and factor_ok),
        "profit_factor_below_1_15_discard": bool(
            holdout.get("trades", 0)
            and isinstance(factor, (float, int))
            and factor < 1.15
        ),
        "max_drawdown_within_20_percent_of_control": bool(drawdown_ok),
        "variant_max_drawdown_usd": drawdown,
        "control_max_drawdown_usd": control_drawdown,
        "max_allowed_drawdown_usd": control_drawdown * 1.20 if control_drawdown is not None else None,
    }


def walk_forward_report(
    candles: list[list[Any]],
    periods: int = 5,
    holdout_fraction: float = 0.20,
    fee_rate: float = DEFAULT_FEE,
    slippage: float = DEFAULT_SLIPPAGE,
    interval: str = "1m",
) -> dict[str, Any]:
    """Compare all three variants on identical chronological windows.

    The final 20% is held aside and evaluated independently; neither strategy
    uses it for parameter selection. No model or threshold is optimized here.
    """
    if periods < 1 or not 0 < holdout_fraction < 1:
        raise ValueError("Walk-forward exige periods >= 1 e holdout_fraction entre 0 e 1.")
    indicators = _indicators(candles)
    start = MIN_READY - 1
    usable = len(candles) - start
    development_length = int(usable * (1.0 - holdout_fraction))
    development_end = start + development_length
    period_length = max(1, development_length // periods)

    strategy_windows: dict[str, list[dict[str, Any]]] = {
        CONTROL_STRATEGY: [],
        TREND_CONT_STRATEGY: [],
        GUARDED_STRATEGY: [],
    }
    comparison_windows: list[dict[str, Any]] = []

    for period in range(periods):
        window_start = start + period * period_length
        window_end = development_end if period == periods - 1 else min(
            development_end, window_start + period_length
        )
        if window_end <= window_start:
            raise RuntimeError("Histórico insuficiente para dividir os blocos Walk-Forward.")

        row: dict[str, Any] = {
            "period": period + 1,
            "start": datetime.fromtimestamp(
                candles[window_start][0] / 1000, tz=timezone.utc
            ).isoformat(),
            "end": datetime.fromtimestamp(
                candles[window_end - 1][0] / 1000, tz=timezone.utc
            ).isoformat(),
        }
        for strategy in (CONTROL_STRATEGY, TREND_CONT_STRATEGY, GUARDED_STRATEGY):
            result = run_backtest(
                candles, fee_rate, slippage,
                start_index=window_start, end_index=window_end,
                indicators=indicators, strategy=strategy, interval=interval,
            )
            summary = _without_trade_log(result)
            strategy_windows[strategy].append({
                "period": period + 1,
                "start": row["start"],
                "end": row["end"],
                **summary,
            })
            row[strategy] = summary
        comparison_windows.append(row)

    holdouts: dict[str, dict[str, Any]] = {}
    for strategy in (CONTROL_STRATEGY, TREND_CONT_STRATEGY, GUARDED_STRATEGY):
        holdout_result = run_backtest(
            candles, fee_rate, slippage,
            start_index=development_end, end_index=len(candles),
            indicators=indicators, strategy=strategy, interval=interval,
        )
        holdouts[strategy] = _without_trade_log(holdout_result)

    def positive_period_count(windows: list[dict[str, Any]]) -> int:
        return sum(1 for item in windows if item["net_pnl_usd"] > 0)

    control_positive = positive_period_count(strategy_windows[CONTROL_STRATEGY])
    variant_positive = positive_period_count(strategy_windows[TREND_CONT_STRATEGY])
    guarded_positive = positive_period_count(strategy_windows[GUARDED_STRATEGY])
    decisions: dict[str, dict[str, Any]] = {}
    for strategy in (CONTROL_STRATEGY, TREND_CONT_STRATEGY, GUARDED_STRATEGY):
        holdout = holdouts[strategy]
        factor = holdout.get("profit_factor")
        holdout_positive = float(holdout.get("net_pnl_usd", 0.0)) > 0
        factor_pass = factor == "INFINITY" or (
            isinstance(factor, (int, float)) and factor > 1.25
        )
        reasons = []
        if not holdout_positive:
            reasons.append("HOLDOUT_NET_PNL_NOT_POSITIVE")
        if not factor_pass:
            reasons.append("HOLDOUT_PROFIT_FACTOR_NOT_ABOVE_1_25")
        decisions[strategy] = {
            "status": "APPROVED_FOR_FURTHER_RISK_REVIEW" if not reasons else "REJECTED_FOR_THIS_SAMPLE",
            "holdout_net_positive": holdout_positive,
            "holdout_profit_factor_above_1_25": bool(factor_pass),
            "development_positive_periods": positive_period_count(strategy_windows[strategy]),
            "development_periods": periods,
            "rejection_reasons": reasons,
            "live_trading_authorized": False,
        }
    exit_audit: dict[str, Any] = {"variants": {}, "entry_strategy": GUARDED_STRATEGY}
    exit_holdouts: dict[str, dict[str, Any]] = {}
    for variant_name, raw_config in EXIT_VARIANTS.items():
        config = {**raw_config, "name": variant_name}
        variant_windows = []
        for period in range(periods):
            window_start = start + period * period_length
            window_end = development_end if period == periods - 1 else min(
                development_end, window_start + period_length
            )
            tested = run_backtest(
                candles, fee_rate, slippage,
                start_index=window_start, end_index=window_end,
                indicators=indicators, strategy=GUARDED_STRATEGY,
                interval=interval, exit_variant=config,
            )
            variant_windows.append({
                "period": period + 1,
                "start": datetime.fromtimestamp(
                    candles[window_start][0] / 1000, tz=timezone.utc
                ).isoformat(),
                "end": datetime.fromtimestamp(
                    candles[window_end - 1][0] / 1000, tz=timezone.utc
                ).isoformat(),
                **_without_trade_log(tested),
            })
        tested_holdout = run_backtest(
            candles, fee_rate, slippage,
            start_index=development_end, end_index=len(candles),
            indicators=indicators, strategy=GUARDED_STRATEGY,
            interval=interval, exit_variant=config,
        )
        holdout_summary = _without_trade_log(tested_holdout)
        exit_holdouts[variant_name] = holdout_summary
        positive_periods = sum(1 for row in variant_windows if row["net_pnl_usd"] > 0)
        factor = holdout_summary.get("profit_factor")
        factor_pass = factor == "INFINITY" or (
            isinstance(factor, (float, int)) and factor > 1.25
        )
        holdout_positive = float(holdout_summary.get("net_pnl_usd", 0.0)) > 0
        exit_audit["variants"][variant_name] = {
            "configuration": config,
            "development_windows": variant_windows,
            "development_positive_periods": positive_periods,
            "development_periods": periods,
            "final_holdout": holdout_summary,
            "decision": {
                "holdout_net_positive": holdout_positive,
                "holdout_profit_factor_above_1_25": bool(factor_pass),
                "all_five_walk_forward_periods_positive": positive_periods == periods,
                "live_trading_authorized": False,
                "status": (
                    "PASS_REQUIRES_SEPARATE_RISK_REVIEW"
                    if holdout_positive and factor_pass and positive_periods == periods
                    else "REJECTED_FOR_THIS_SAMPLE"
                ),
            },
        }

    baseline_dd = float(exit_holdouts.get("Baseline", {}).get("max_drawdown_usd", 0.0) or 0.0)
    for variant_name, variant_report in exit_audit["variants"].items():
        variant_dd = float(exit_holdouts[variant_name].get("max_drawdown_usd", 0.0) or 0.0)
        dd_ok = baseline_dd > 0 and variant_dd <= baseline_dd * 1.20
        variant_report["decision"]["holdout_drawdown_within_20_percent_of_baseline"] = dd_ok
        checks = variant_report["decision"]
        checks["live_trading_authorized"] = False
        passed = (
            checks["holdout_net_positive"]
            and checks["holdout_profit_factor_above_1_25"]
            and checks["all_five_walk_forward_periods_positive"]
            and dd_ok
        )
        checks["status"] = "PASS_REQUIRES_SEPARATE_RISK_REVIEW" if passed else "REJECTED_FOR_THIS_SAMPLE"

    return {
        "exit_audit": exit_audit,
        "walk_forward_periods": periods,
        "development_positive_periods": control_positive,
        "development_consistency": control_positive / periods,
        "development_windows": strategy_windows[CONTROL_STRATEGY],
        "final_holdout": holdouts[CONTROL_STRATEGY],
        "variant_b": {
            "strategy": TREND_CONT_STRATEGY,
            "development_positive_periods": variant_positive,
            "development_consistency": variant_positive / periods,
            "development_windows": strategy_windows[TREND_CONT_STRATEGY],
            "final_holdout": holdouts[TREND_CONT_STRATEGY],
            "final_holdout_acceptance_checks": _acceptance_checks(
                holdouts[TREND_CONT_STRATEGY], holdouts[CONTROL_STRATEGY]
            ),
        },
        "comparison_windows": comparison_windows,
        "guarded": {
            "strategy": GUARDED_STRATEGY,
            "development_positive_periods": guarded_positive,
            "development_consistency": guarded_positive / periods,
            "development_windows": strategy_windows[GUARDED_STRATEGY],
            "final_holdout": holdouts[GUARDED_STRATEGY],
            "final_holdout_acceptance_checks": _acceptance_checks(
                holdouts[GUARDED_STRATEGY], holdouts[CONTROL_STRATEGY]
            ),
        },
        "comparison_final_holdout": {
            CONTROL_STRATEGY: holdouts[CONTROL_STRATEGY],
            TREND_CONT_STRATEGY: holdouts[TREND_CONT_STRATEGY],
            GUARDED_STRATEGY: holdouts[GUARDED_STRATEGY],
        },
        "strategy_decisions": decisions,
        "holdout_is_separate": True,
        "parameters_selected_on_holdout": False,
    }


def _write_trade_csv(path: Path, trades: list[dict[str, Any]]) -> None:
    with path.open("w", newline="") as handle:
        if trades:
            writer = csv.DictWriter(handle, fieldnames=trades[0].keys())
            writer.writeheader()
            writer.writerows(trades)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--interval", choices=tuple(INTERVALS), default="1m")
    parser.add_argument("--start-utc", help="Inclusive ISO-8601 UTC replay start, e.g. 2026-12-13T00:30:00Z")
    parser.add_argument("--end-utc", help="Exclusive ISO-8601 UTC replay end, e.g. 2026-12-13T01:15:00Z")
    parser.add_argument("--fee", type=float, default=DEFAULT_FEE, help="fee per side; default 0.02 percent")
    parser.add_argument("--slippage-bps", type=float, default=5.0)
    parser.add_argument("--initial-capital", type=float, default=INITIAL_CAPITAL)
    parser.add_argument("--position-percent", type=float, default=POSITION_PERCENT)
    parser.add_argument("--out", default="backtest-results")
    args = parser.parse_args()

    fee_rate = args.fee
    slippage = args.slippage_bps / 10_000.0
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    if bool(args.start_utc) != bool(args.end_utc):
        parser.error("--start-utc e --end-utc precisam ser usados juntos.")

    if args.start_utc and args.end_utc:
        if args.interval != "1m":
            parser.error("Os replays históricos fixos de 12/12 estão definidos em 1m.")
        candles, start_index, end_index = fetch_history_range(args.start_utc, args.end_utc)
        indicators = _indicators(candles)
        original = run_backtest(
            candles, fee_rate, slippage, args.initial_capital, args.position_percent,
            start_index, end_index, indicators, strategy=CONTROL_STRATEGY,
        )
        variant_b = run_backtest(
            candles, fee_rate, slippage, args.initial_capital, args.position_percent,
            start_index, end_index, indicators, strategy=TREND_CONT_STRATEGY,
        )
        guarded = run_backtest(
            candles, fee_rate, slippage, args.initial_capital, args.position_percent,
            start_index, end_index, indicators, strategy=GUARDED_STRATEGY,
        )
        output = {
            "mode": "bounded_historical_replay",
            "start_utc_inclusive": _parse_utc(args.start_utc).isoformat(),
            "end_utc_exclusive": _parse_utc(args.end_utc).isoformat(),
            "warmup_candles": start_index,
            "candles_in_test_window": end_index - start_index,
            "fee_per_side": fee_rate,
            "slippage_per_side": slippage,
            "original": _without_trade_log(original),
            "variant_b": _without_trade_log(variant_b),
            "guarded": _without_trade_log(guarded),
            "variant_b_acceptance_checks": _acceptance_checks(
                _without_trade_log(variant_b), _without_trade_log(original)
            ),
            "guarded_acceptance_checks": _acceptance_checks(
                _without_trade_log(guarded), _without_trade_log(original)
            ),
        }
        _write_trade_csv(out_dir / "trades-original.csv", original["trade_log"])
        _write_trade_csv(out_dir / "trades-variant-b.csv", variant_b["trade_log"])
        _write_trade_csv(out_dir / "trades-guarded.csv", guarded["trade_log"])
        # Keep the historical default artifact name for the control strategy.
        _write_trade_csv(out_dir / "trades.csv", original["trade_log"])
    else:
        candles = fetch_history(args.days, interval=args.interval)
        if len(candles) < MIN_READY + 2:
            raise RuntimeError(f"Histórico insuficiente: apenas {len(candles)} candles fechados em {args.interval}.")

        indicators = _indicators(candles)
        overall = run_backtest(
            candles, fee_rate, slippage, args.initial_capital,
            args.position_percent, indicators=indicators, strategy=CONTROL_STRATEGY,
            interval=args.interval,
        )
        overall_variant_b = run_backtest(
            candles, fee_rate, slippage, args.initial_capital,
            args.position_percent, indicators=indicators, strategy=TREND_CONT_STRATEGY,
            interval=args.interval,
        )
        overall_guarded = run_backtest(
            candles, fee_rate, slippage, args.initial_capital,
            args.position_percent, indicators=indicators, strategy=GUARDED_STRATEGY,
            interval=args.interval,
        )
        overall_exit_variants: dict[str, Any] = {}
        for variant_name, raw_config in EXIT_VARIANTS.items():
            config = {**raw_config, "name": variant_name}
            tested = run_backtest(
                candles, fee_rate, slippage, args.initial_capital,
                args.position_percent, indicators=indicators,
                strategy=GUARDED_STRATEGY, interval=args.interval,
                exit_variant=config,
            )
            overall_exit_variants[variant_name] = _without_trade_log(tested)
            filename = "trades-" + variant_name.lower().replace(" ", "-") + ".csv"
            _write_trade_csv(out_dir / filename, tested["trade_log"])
        walk_forward = walk_forward_report(
            candles, periods=5, holdout_fraction=0.20,
            fee_rate=fee_rate, slippage=slippage, interval=args.interval,
        )
        output = {
            "period_days_requested": args.days,
            "candles_closed": len(candles),
            "from": datetime.fromtimestamp(candles[0][0] / 1000, tz=timezone.utc).isoformat(),
            "to": datetime.fromtimestamp(candles[-1][0] / 1000, tz=timezone.utc).isoformat(),
            "overall": _without_trade_log(overall),
            "overall_variant_b": _without_trade_log(overall_variant_b),
            "overall_guarded": _without_trade_log(overall_guarded),
            "overall_exit_variants": overall_exit_variants,
            "interval": args.interval,
            "walk_forward": walk_forward,
        }
        _write_trade_csv(out_dir / "trades.csv", overall["trade_log"])
        _write_trade_csv(out_dir / "trades-variant-b.csv", overall_variant_b["trade_log"])
        _write_trade_csv(out_dir / "trades-guarded.csv", overall_guarded["trade_log"])

    (out_dir / "summary.json").write_text(json.dumps(output, indent=2, allow_nan=False))
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
