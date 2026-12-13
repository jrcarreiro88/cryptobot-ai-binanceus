"""Research-only PR #74 audit. This module never submits orders or imports live_trader.

Block 1 isolates break-even triggers on a fixed GUARDED entry stream.
Block 2 evaluates 1h EMA/ADX regime filters with sample-sufficiency gates.
All backtests are offline research against public Binance.US klines.
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from pine_scalping_strategy import _indicators
from pine_trend_cont_guarded_strategy import STRATEGY_ID, signal_at

BASE_URL = "https://api.binance.us"
SYMBOL_DEFAULT = "BTCUSD"
INTERVAL = "1h"
INTERVAL_MS = 3_600_000
WARMUP_BARS = 210
MIN_TRADES_PER_PERIOD = 20
INITIAL_CAPITAL_USD = 20.0
FIXED_NOTIONAL_USD = 19.0
DEFAULT_FEE_PER_SIDE = 0.0002
DEFAULT_SLIPPAGE_PER_SIDE = 0.0005
ROUND_TRIP_COST_BPS = 14.0
DEVELOPMENT_PERIODS = 5
HOLDOUT_FRACTION = 0.20

BE_VARIANTS = {
    "BE_OFF": {"stop_atr": 1.0, "target_atr": 2.0, "breakeven_atr": None},
    "BE_50%": {"stop_atr": 1.0, "target_atr": 2.0, "breakeven_atr": 1.0},
    "BE_75%": {"stop_atr": 1.0, "target_atr": 2.0, "breakeven_atr": 1.5},
}
REGIME_FILTERS = {
    "EMA_50_GT_EMA_200": "ema",
    "ADX_14_GT_20": "adx",
    "EMA_AND_ADX": "combined",
}


def _iso_ms(value: int) -> str:
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat()


def fetch_history(days: int, symbol: str = SYMBOL_DEFAULT) -> list[list[Any]]:
    """Fetch closed 1h candles with pagination; never create or fill candles."""
    if days <= 0:
        raise ValueError("days precisa ser positivo.")
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - days * 86_400_000
    cursor = start_ms
    rows: list[list[Any]] = []

    while cursor < end_ms:
        response = None
        last_error: Exception | None = None
        for attempt in range(4):
            try:
                response = requests.get(
                    BASE_URL + "/api/v3/klines",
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
                break
            except Exception as exc:  # API rate limits/transient gateway errors
                last_error = exc
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
        if response is None:
            raise RuntimeError(f"Binance.US não respondeu: {last_error}")
        batch = response.json()
        if not batch:
            break

        for row in batch:
            open_time = int(row[0])
            if open_time + INTERVAL_MS <= end_ms:
                rows.append([
                    open_time, float(row[1]), float(row[2]), float(row[3]),
                    float(row[4]), float(row[5]),
                ])

        last_open = int(batch[-1][0])
        next_cursor = last_open + INTERVAL_MS
        if next_cursor <= cursor:
            raise RuntimeError("Paginação Binance.US não avançou.")
        cursor = next_cursor
        if last_open + INTERVAL_MS >= end_ms:
            break
        # Do not stop on a short page: later candles may still exist after a gap.
        time.sleep(0.05)

    unique = {int(row[0]): row for row in rows}
    return [unique[key] for key in sorted(unique)]


def _find_segments(candles: list[list[Any]]) -> tuple[list[tuple[int, int]], list[dict[str, Any]]]:
    """Split at every non-hourly timestamp delta. No synthetic candles are inserted."""
    if not candles:
        return [], []
    boundaries = [0]
    gaps: list[dict[str, Any]] = []
    for index in range(1, len(candles)):
        previous = int(candles[index - 1][0])
        current = int(candles[index][0])
        delta = current - previous
        if delta != INTERVAL_MS:
            boundaries.append(index)
            missing = None
            if delta > 0 and delta % INTERVAL_MS == 0:
                missing = max(0, delta // INTERVAL_MS - 1)
            gaps.append({
                "previous_candle_open_utc": _iso_ms(previous),
                "next_candle_open_utc": _iso_ms(current),
                "observed_delta_seconds": delta / 1000.0,
                "expected_delta_seconds": 3600,
                "estimated_missing_hourly_candles": missing,
            })
    boundaries.append(len(candles))
    segments = [
        (boundaries[i], boundaries[i + 1])
        for i in range(len(boundaries) - 1)
        if boundaries[i + 1] > boundaries[i]
    ]
    return segments, gaps


def build_market_context(candles: list[list[Any]]) -> dict[str, Any]:
    """Reinitialize every shared indicator after each gap and enforce 210 warm-up bars."""
    if not candles:
        raise ValueError("Histórico vazio.")
    segments, gaps = _find_segments(candles)
    contexts: list[dict[str, Any]] = []
    context_by_index: dict[int, dict[str, Any]] = {}
    eligible_indices: list[int] = []
    signal_map: dict[int, dict[str, Any]] = {}
    segment_reports: list[dict[str, Any]] = []

    for segment_id, (start, end) in enumerate(segments, start=1):
        segment_candles = candles[start:end]
        indicators = _indicators(segment_candles)
        context = {
            "segment_id": segment_id,
            "start": start,
            "end": end,
            "candles": segment_candles,
            "indicators": indicators,
        }
        contexts.append(context)
        for absolute_index in range(start, end):
            context_by_index[absolute_index] = context

        # Include the final candle as an exit-only candle. Entries require a next
        # candle inside the same uninterrupted segment/window.
        first_ready = min(WARMUP_BARS, len(segment_candles))
        eligible_indices.extend(range(start + first_ready, end))
        for local_index in range(WARMUP_BARS, max(WARMUP_BARS, len(segment_candles) - 1)):
            plan = signal_at(segment_candles, indicators, local_index)
            if plan is not None:
                signal_map[start + local_index] = plan

        segment_reports.append({
            "segment_id": segment_id,
            "start_utc": _iso_ms(int(segment_candles[0][0])),
            "end_utc": _iso_ms(int(segment_candles[-1][0])),
            "candles": len(segment_candles),
            "warmup_bars_required": WARMUP_BARS,
            "evaluation_candles_after_warmup": max(0, len(segment_candles) - WARMUP_BARS),
            "indicators_reinitialized": True,
        })

    quality = {
        "continuity_policy": "NO_IMPUTATION",
        "synthetic_candles_created": 0,
        "forward_fill_used": False,
        "interpolation_used": False,
        "expected_interval_seconds": 3600,
        "gap_count": len(gaps),
        "gaps": gaps,
        "segment_count": len(segments),
        "segments": segment_reports,
        "indicator_warmup_restarted_after_each_gap": True,
        "trade_state_carried_across_gaps": False,
    }
    return {
        "contexts": contexts,
        "context_by_index": context_by_index,
        "eligible_indices": eligible_indices,
        "signal_map": signal_map,
        "data_quality": quality,
    }


def _make_windows(eligible_indices: list[int]) -> tuple[list[list[int]], list[int]]:
    if len(eligible_indices) < 10:
        raise RuntimeError(
            f"Amostra de candles elegíveis insuficiente para 5 períodos + holdout: {len(eligible_indices)}."
        )
    development_count = int(len(eligible_indices) * (1.0 - HOLDOUT_FRACTION))
    development = eligible_indices[:development_count]
    holdout = eligible_indices[development_count:]
    if len(development) < DEVELOPMENT_PERIODS or not holdout:
        raise RuntimeError("Não há candles elegíveis suficientes para dividir Walk-Forward e holdout.")
    periods = []
    for period in range(DEVELOPMENT_PERIODS):
        left = (period * len(development)) // DEVELOPMENT_PERIODS
        right = ((period + 1) * len(development)) // DEVELOPMENT_PERIODS
        periods.append(development[left:right])
    if any(not item for item in periods):
        raise RuntimeError("Um período Walk-Forward ficou vazio.")
    return periods, holdout


def _contiguous_runs(indices: list[int]) -> list[tuple[int, int]]:
    if not indices:
        return []
    ordered = sorted(set(indices))
    runs: list[tuple[int, int]] = []
    start = previous = ordered[0]
    for current in ordered[1:]:
        if current != previous + 1:
            runs.append((start, previous + 1))
            start = current
        previous = current
    runs.append((start, previous + 1))
    return runs


def _window_end_reason(
    run_end: int,
    context: dict[str, Any],
    candle_count: int,
) -> str:
    if run_end < context["end"]:
        return "WINDOW_END"
    return "DATA_GAP_FLATTEN" if context["end"] < candle_count else "DATA_END"


def simulate_one_trade(
    candles: list[list[Any]],
    signal_index: int,
    plan: dict[str, Any],
    run_end: int,
    exit_variant: dict[str, Any],
    fee_rate: float = DEFAULT_FEE_PER_SIDE,
    slippage: float = DEFAULT_SLIPPAGE_PER_SIDE,
    notional: float = FIXED_NOTIONAL_USD,
    end_reason: str = "WINDOW_END",
) -> dict[str, Any] | None:
    """One fixed-notional trade; BE detected at candle close protects from next candle."""
    entry_index = signal_index + 1
    if entry_index >= run_end:
        return None
    reference_entry = float(plan["reference_entry"])
    atr = float(plan["atr"])
    if atr <= 0 or notional <= 0:
        return None

    entry_price = float(candles[entry_index][1]) * (1.0 + slippage)
    quantity = notional / entry_price
    entry_fee = notional * fee_rate
    stop = reference_entry - atr * float(exit_variant["stop_atr"])
    target = reference_entry + atr * float(exit_variant["target_atr"])
    be_atr = exit_variant.get("breakeven_atr")
    trigger = (
        reference_entry + atr * float(be_atr)
        if be_atr is not None else float("inf")
    )
    current_stop = stop
    breakeven_active = False
    exit_price: float | None = None
    exit_reason: str | None = None
    exit_index = run_end - 1

    for index in range(entry_index, run_end):
        candle = candles[index]
        open_price, high, low = float(candle[1]), float(candle[2]), float(candle[3])
        if open_price <= current_stop:
            exit_price = open_price * (1.0 - slippage)
            exit_reason = "BE_STOP_GAP" if breakeven_active else "STOP_GAP"
        elif open_price >= target:
            exit_price = open_price * (1.0 - slippage)
            exit_reason = "TARGET_GAP"
        elif low <= current_stop and high >= target:
            exit_price = current_stop * (1.0 - slippage)
            exit_reason = "BE_STOP_STOP_FIRST" if breakeven_active else "BOTH_TOUCHED_STOP_FIRST"
        elif low <= current_stop:
            exit_price = current_stop * (1.0 - slippage)
            exit_reason = "BREAKEVEN" if breakeven_active else "STOP"
        elif high >= target:
            exit_price = target * (1.0 - slippage)
            exit_reason = "TARGET"

        if exit_price is not None:
            exit_index = index
            break

        # Trigger is observed on this closed candle; new stop is active next bar.
        if not breakeven_active and high >= trigger:
            current_stop = entry_price / max(1.0 - slippage, 1e-12)
            breakeven_active = True

    if exit_price is None:
        last_candle = candles[run_end - 1]
        exit_price = float(last_candle[4]) * (1.0 - slippage)
        exit_reason = end_reason
        exit_index = run_end - 1

    exit_quote = exit_price * quantity
    exit_fee = exit_quote * fee_rate
    gross_pnl = (exit_price - entry_price) * quantity
    net_pnl = gross_pnl - entry_fee - exit_fee
    net_return_bps = (net_pnl / notional) * 10_000.0

    return {
        "signal_index": signal_index,
        "signal_time_utc": _iso_ms(int(candles[signal_index][0])),
        "entry_index": entry_index,
        "entry_time_utc": _iso_ms(int(candles[entry_index][0])),
        "entry_price_including_slippage": entry_price,
        "entry_notional_usd": notional,
        "quantity_btc": quantity,
        "exit_index": exit_index,
        "exit_time_utc": _iso_ms(int(candles[exit_index][0])),
        "exit_price_including_slippage": exit_price,
        "exit_reason": exit_reason,
        "breakeven_trigger_atr": be_atr,
        "breakeven_activated": breakeven_active,
        "gross_pnl_usd": gross_pnl,
        "entry_fee_usd": entry_fee,
        "exit_fee_usd": exit_fee,
        "total_fees_usd": entry_fee + exit_fee,
        "net_pnl_usd": net_pnl,
        "net_return_bps": net_return_bps,
    }


def _profit_factor(trades: list[dict[str, Any]]) -> float | str | None:
    gross_profit = sum(max(0.0, float(t["net_pnl_usd"])) for t in trades)
    gross_loss = abs(sum(min(0.0, float(t["net_pnl_usd"])) for t in trades))
    if gross_loss == 0:
        return "INFINITY" if gross_profit > 0 else None
    return gross_profit / gross_loss


def summarize_trades(
    trades: list[dict[str, Any]],
    initial_capital: float | None = None,
) -> dict[str, Any]:
    pnls = [float(item["net_pnl_usd"]) for item in trades]
    returns = [float(item["net_return_bps"]) for item in trades]
    total = len(trades)
    result: dict[str, Any] = {
        "completed_trades": total,
        "wins": sum(value > 0 for value in pnls),
        "losses": sum(value < 0 for value in pnls),
        "net_pnl_usd": sum(pnls),
        "net_expectancy_usd_per_trade": sum(pnls) / total if total else 0.0,
        "net_expectancy_bps_per_trade": sum(returns) / total if total else 0.0,
        "profit_factor": _profit_factor(trades),
        "gross_profit_usd": sum(max(0.0, float(t["net_pnl_usd"])) for t in trades),
        "gross_loss_usd": abs(sum(min(0.0, float(t["net_pnl_usd"])) for t in trades)),
        "fees_usd": sum(float(t["total_fees_usd"]) for t in trades),
    }
    if initial_capital is None:
        result.update({
            "portfolio_equity_calculated": False,
            "max_drawdown_usd": None,
            "max_drawdown_percent": None,
            "drawdown_note": "Não é uma carteira: entradas independentes podem se sobrepor.",
        })
    else:
        equity = peak = float(initial_capital)
        max_drawdown = 0.0
        for pnl in pnls:
            equity += pnl
            peak = max(peak, equity)
            max_drawdown = max(max_drawdown, peak - equity)
        result.update({
            "portfolio_equity_calculated": True,
            "initial_capital_usd": initial_capital,
            "ending_equity_usd": equity,
            "max_drawdown_usd": max_drawdown,
            "max_drawdown_percent": (max_drawdown / peak * 100.0) if peak else 0.0,
        })
    return result


def _max_concurrent_trades(trades: list[dict[str, Any]]) -> int:
    events: list[tuple[int, int]] = []
    for trade in trades:
        events.append((int(trade["entry_index"]), 1))
        # Exit is processed before a new entry on the same next-bar boundary.
        events.append((int(trade["exit_index"]) + 1, -1))
    active = maximum = 0
    for _, delta in sorted(events, key=lambda item: (item[0], item[1])):
        active += delta
        maximum = max(maximum, active)
    return maximum


def run_sequential_window(
    candles: list[list[Any]],
    window_indices: list[int],
    signal_map: dict[int, dict[str, Any]],
    context_by_index: dict[int, dict[str, Any]],
    exit_variant: dict[str, Any],
    fee_rate: float,
    slippage: float,
) -> dict[str, Any]:
    """Single-position portfolio: fixed $19 notional, $20 starting capital, no compounding."""
    trades: list[dict[str, Any]] = []
    for run_start, run_end in _contiguous_runs(window_indices):
        context = context_by_index[run_start]
        end_reason = _window_end_reason(run_end, context, len(candles))
        index = run_start
        while index < run_end - 1:
            plan = signal_map.get(index)
            if plan is None:
                index += 1
                continue
            trade = simulate_one_trade(
                candles, index, plan, run_end, exit_variant,
                fee_rate, slippage, FIXED_NOTIONAL_USD, end_reason,
            )
            if trade is None:
                index += 1
                continue
            trades.append(trade)
            if int(trade["exit_index"]) >= run_end - 1:
                break
            # Match the existing engine: after an exit, a fresh signal on that
            # same close may be considered for an entry on the next candle.
            index = int(trade["exit_index"])

    summary = summarize_trades(trades, initial_capital=INITIAL_CAPITAL_USD)
    summary.update({
        "position_policy": "SEQUENTIAL_SINGLE_POSITION",
        "starting_capital_usd": INITIAL_CAPITAL_USD,
        "fixed_position_notional_usd": FIXED_NOTIONAL_USD,
        "compounding": False,
        "maximum_concurrent_trades": 1 if trades else 0,
        "trade_log": trades,
    })
    return summary


def run_signal_locked_window(
    candles: list[list[Any]],
    window_indices: list[int],
    signal_map: dict[int, dict[str, Any]],
    context_by_index: dict[int, dict[str, Any]],
    exit_variant: dict[str, Any],
    fee_rate: float,
    slippage: float,
) -> dict[str, Any]:
    """Replay every frozen entry independently; overlapping positions are not a portfolio."""
    trades: list[dict[str, Any]] = []
    for run_start, run_end in _contiguous_runs(window_indices):
        context = context_by_index[run_start]
        end_reason = _window_end_reason(run_end, context, len(candles))
        signal_indices = [
            index for index in sorted(signal_map)
            if run_start <= index < run_end - 1
        ]
        for index in signal_indices:
            trade = simulate_one_trade(
                candles, index, signal_map[index], run_end, exit_variant,
                fee_rate, slippage, FIXED_NOTIONAL_USD, end_reason,
            )
            if trade is not None:
                trades.append(trade)

    summary = summarize_trades(trades, initial_capital=None)
    summary.update({
        "replay_policy": "SIGNAL_LOCKED_INDEPENDENT_PER_SIGNAL",
        "fixed_notional_per_signal_usd": FIXED_NOTIONAL_USD,
        "signal_entries_simulated": len(trades),
        "maximum_concurrent_trades": _max_concurrent_trades(trades),
        "portfolio_pnl_or_equity_inferred": False,
        "trade_log": trades,
    })
    return summary


def _aggregate_periods(items: list[dict[str, Any]], locked: bool) -> dict[str, Any]:
    trades = [trade for item in items for trade in item["trade_log"]]
    summary = summarize_trades(trades, initial_capital=None)
    summary["periods_included"] = len(items)
    summary["sum_of_independent_period_net_pnl_usd"] = summary["net_pnl_usd"]
    if locked:
        summary.update({
            "maximum_concurrent_trades_across_periods": max(
                (int(item["maximum_concurrent_trades"]) for item in items), default=0
            ),
            "portfolio_pnl_or_equity_inferred": False,
        })
    else:
        summary.update({
            "portfolio_equity_calculated": False,
            "drawdown_note": "Drawdown é reportado separadamente por período; os períodos reiniciam a carteira.",
        })
    return summary


def run_block1(
    candles: list[list[Any]],
    windows: list[list[int]],
    holdout: list[int],
    signal_map: dict[int, dict[str, Any]],
    context_by_index: dict[int, dict[str, Any]],
    fee_rate: float,
    slippage: float,
) -> dict[str, Any]:
    results: dict[str, Any] = {
        "entry_strategy": STRATEGY_ID,
        "timeframe": "1h",
        "fixed_stop_atr": 1.0,
        "fixed_target_atr": 2.0,
        "initial_capital_usd": INITIAL_CAPITAL_USD,
        "fixed_notional_usd": FIXED_NOTIONAL_USD,
        "commission_per_side": fee_rate,
        "slippage_per_side": slippage,
        "round_trip_cost_bps": (2.0 * fee_rate + 2.0 * slippage) * 10_000.0,
        "walk_forward_periods": DEVELOPMENT_PERIODS,
        "holdout_fraction": HOLDOUT_FRACTION,
        "holdout_is_separate": True,
        "entry_signal_count_before_exit_simulation": len(signal_map),
        "variants": {},
    }

    for variant_name, config in BE_VARIANTS.items():
        variant_config = {**config, "name": variant_name}
        period_rows = []
        sequential_items = []
        locked_items = []
        for period_number, indices in enumerate(windows, start=1):
            sequential = run_sequential_window(
                candles, indices, signal_map, context_by_index,
                variant_config, fee_rate, slippage,
            )
            locked = run_signal_locked_window(
                candles, indices, signal_map, context_by_index,
                variant_config, fee_rate, slippage,
            )
            sequential_items.append(sequential)
            locked_items.append(locked)
            period_rows.append({
                "period": period_number,
                "start_utc": _iso_ms(int(candles[indices[0]][0])),
                "end_utc": _iso_ms(int(candles[indices[-1]][0])),
                "sequential": sequential,
                "signal_locked": locked,
            })

        sequential_holdout = run_sequential_window(
            candles, holdout, signal_map, context_by_index,
            variant_config, fee_rate, slippage,
        )
        locked_holdout = run_signal_locked_window(
            candles, holdout, signal_map, context_by_index,
            variant_config, fee_rate, slippage,
        )
        if len({item["completed_trades"] for item in locked_items + [locked_holdout]}) > 1:
            # Different periods naturally have different signal counts; the
            # equality requirement is checked across BE variants below.
            pass
        results["variants"][variant_name] = {
            "configuration": variant_config,
            "walk_forward": period_rows,
            "final_holdout": {
                "sequential": sequential_holdout,
                "signal_locked": locked_holdout,
            },
            "sequential_aggregate_across_independent_periods": _aggregate_periods(
                sequential_items + [sequential_holdout], locked=False
            ),
            "signal_locked_aggregate_across_independent_periods": _aggregate_periods(
                locked_items + [locked_holdout], locked=True
            ),
            "live_trading_authorized": False,
        }

    # Signal-locked runs must always use precisely the same frozen entry list.
    locked_counts = {
        variant: [
            row["signal_locked"]["signal_entries_simulated"]
            for row in data["walk_forward"]
        ] + [data["final_holdout"]["signal_locked"]["signal_entries_simulated"]]
        for variant, data in results["variants"].items()
    }
    if len({tuple(value) for value in locked_counts.values()}) != 1:
        raise AssertionError("As variantes BE não estão usando a mesma lista de sinais.")
    results["signal_locked_entry_counts_identical_across_variants"] = True
    results["signal_locked_entry_counts_by_period"] = locked_counts["BE_OFF"]
    results["live_trading_authorized"] = False
    return results


def _filtered_signals(
    signal_map: dict[int, dict[str, Any]],
    context_by_index: dict[int, dict[str, Any]],
    filter_kind: str,
) -> dict[int, dict[str, Any]]:
    filtered: dict[int, dict[str, Any]] = {}
    for index, plan in signal_map.items():
        context = context_by_index[index]
        local = index - context["start"]
        indicators = context["indicators"]
        ema50 = indicators["ema_50"][local]
        ema200 = indicators["ema_200"][local]
        adx14 = indicators["adx_14"][local]
        if ema50 is None or ema200 is None or adx14 is None:
            continue
        ema_ok = float(ema50) > float(ema200)
        adx_ok = float(adx14) > 20.0
        passed = (
            ema_ok if filter_kind == "ema"
            else adx_ok if filter_kind == "adx"
            else (ema_ok and adx_ok)
        )
        if passed:
            filtered[index] = plan
    return filtered


def _profit_factor_pass(value: float | str | None) -> bool:
    return value == "INFINITY" or (
        isinstance(value, (int, float)) and float(value) > 1.25
    )


def _period_score(
    filtered: dict[str, Any],
    baseline: dict[str, Any],
) -> dict[str, Any]:
    trades = int(filtered["completed_trades"])
    sufficient = trades >= MIN_TRADES_PER_PERIOD
    drawdown = float(filtered["max_drawdown_usd"] or 0.0)
    baseline_drawdown = float(baseline["max_drawdown_usd"] or 0.0)
    drawdown_controlled = drawdown <= baseline_drawdown
    positive_expectancy = float(filtered["net_expectancy_usd_per_trade"]) > 0
    factor_pass = _profit_factor_pass(filtered["profit_factor"])
    if not sufficient:
        status = "INSUFFICIENT_SAMPLE"
    elif positive_expectancy and factor_pass and drawdown_controlled:
        status = "APPROVED"
    else:
        status = "REJECTED"
    return {
        "trades": trades,
        "minimum_trades_required": MIN_TRADES_PER_PERIOD,
        "sample_sufficient": sufficient,
        "positive_net_expectancy": positive_expectancy,
        "profit_factor_above_1_25": factor_pass,
        "drawdown_controlled_vs_unfiltered_exit_a": drawdown_controlled,
        "filtered_max_drawdown_usd": drawdown,
        "unfiltered_exit_a_max_drawdown_usd": baseline_drawdown,
        "status": status,
    }


def _scorecard_summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    statuses = [row["scorecard"]["status"] for row in rows]
    return {
        "approved": statuses.count("APPROVED"),
        "insufficient": statuses.count("INSUFFICIENT_SAMPLE"),
        "rejected": statuses.count("REJECTED"),
        "periods_total": len(statuses),
    }


def run_block2(
    candles: list[list[Any]],
    windows: list[list[int]],
    holdout: list[int],
    signal_map: dict[int, dict[str, Any]],
    context_by_index: dict[int, dict[str, Any]],
    fee_rate: float,
    slippage: float,
) -> dict[str, Any]:
    exit_a = {
        "name": "EXIT_A_BE_OFF",
        "stop_atr": 1.0,
        "target_atr": 2.0,
        "breakeven_atr": None,
    }
    baseline_development = []
    baseline_holdout = run_sequential_window(
        candles, holdout, signal_map, context_by_index, exit_a, fee_rate, slippage
    )
    for period_number, indices in enumerate(windows, start=1):
        baseline_development.append(run_sequential_window(
            candles, indices, signal_map, context_by_index, exit_a, fee_rate, slippage
        ))

    result: dict[str, Any] = {
        "timeframe": "1h",
        "entry_strategy": STRATEGY_ID,
        "exit": {"stop_atr": 1.0, "target_atr": 2.0, "breakeven": "OFF"},
        "regime_indicators": {
            "ema_fast_key": "ema_50",
            "ema_slow_key": "ema_200",
            "adx_key": "adx_14",
            "adx_method": "Wilder +DM/-DM, Wilder-smoothed TR/DM, DX, Wilder-smoothed ADX",
        },
        "minimum_trades_per_period": MIN_TRADES_PER_PERIOD,
        "unfiltered_exit_a_reference": {
            "walk_forward": baseline_development,
            "final_holdout": baseline_holdout,
        },
        "filters": {},
        "holdout_excluded_from_selection": True,
        "live_trading_authorized": False,
    }

    for filter_name, filter_kind in REGIME_FILTERS.items():
        filtered_map = _filtered_signals(signal_map, context_by_index, filter_kind)
        period_rows = []
        for period_number, indices in enumerate(windows, start=1):
            baseline = baseline_development[period_number - 1]
            filtered = run_sequential_window(
                candles, indices, filtered_map, context_by_index,
                exit_a, fee_rate, slippage,
            )
            period_rows.append({
                "period": period_number,
                "start_utc": _iso_ms(int(candles[indices[0]][0])),
                "end_utc": _iso_ms(int(candles[indices[-1]][0])),
                "filtered_metrics": filtered,
                "scorecard": _period_score(filtered, baseline),
            })

        filtered_holdout = run_sequential_window(
            candles, holdout, filtered_map, context_by_index,
            exit_a, fee_rate, slippage,
        )
        holdout_score = _period_score(filtered_holdout, baseline_holdout)
        scorecard = _scorecard_summary(period_rows)
        fully_approved = (
            scorecard["approved"] == DEVELOPMENT_PERIODS
            and holdout_score["status"] == "APPROVED"
        )
        overall_status = (
            "PASS_REQUIRES_SEPARATE_RISK_REVIEW"
            if fully_approved else
            "INSUFFICIENT_SAMPLE"
            if scorecard["insufficient"] > 0 or holdout_score["status"] == "INSUFFICIENT_SAMPLE"
            else "REJECTED"
        )
        result["filters"][filter_name] = {
            "raw_guarded_signal_count": len(signal_map),
            "signals_passing_regime_filter": len(filtered_map),
            "signals_removed_by_regime_filter": len(signal_map) - len(filtered_map),
            "walk_forward": period_rows,
            "walk_forward_scorecard": scorecard,
            "final_holdout": {
                "metrics": filtered_holdout,
                "scorecard": holdout_score,
            },
            "decision": {
                "status": overall_status,
                "all_five_periods_approved": scorecard["approved"] == DEVELOPMENT_PERIODS,
                "holdout_approved": holdout_score["status"] == "APPROVED",
                "live_trading_authorized": False,
            },
        }
    return result


def _needs_extended_history(block2: dict[str, Any]) -> dict[str, Any]:
    per_filter: dict[str, int] = {}
    for name, report in block2["filters"].items():
        insufficient = report["walk_forward_scorecard"]["insufficient"]
        if report["final_holdout"]["scorecard"]["status"] == "INSUFFICIENT_SAMPLE":
            insufficient += 1
        per_filter[name] = insufficient
    trigger = any(count >= 4 for count in per_filter.values())
    return {
        "triggered": trigger,
        "rule": "Estender quando qualquer filtro tiver amostra insuficiente em 4 ou mais dos 6 blocos de avaliação da janela de 365d.",
        "insufficient_blocks_by_filter": per_filter,
    }


def analyze_history(
    candles: list[list[Any]],
    days: int,
    symbol: str,
    fee_rate: float,
    slippage: float,
) -> dict[str, Any]:
    context = build_market_context(candles)
    windows, holdout = _make_windows(context["eligible_indices"])
    block1 = run_block1(
        candles, windows, holdout, context["signal_map"],
        context["context_by_index"], fee_rate, slippage,
    )
    block2 = run_block2(
        candles, windows, holdout, context["signal_map"],
        context["context_by_index"], fee_rate, slippage,
    )
    return {
        "status": "COMPLETED",
        "requested_days": days,
        "symbol": symbol,
        "interval": INTERVAL,
        "source": "Binance.US public klines",
        "endpoint": "/api/v3/klines",
        "candles_closed": len(candles),
        "first_candle_utc": _iso_ms(int(candles[0][0])),
        "last_candle_utc": _iso_ms(int(candles[-1][0])),
        "eligible_candles_after_segment_warmup": len(context["eligible_indices"]),
        "raw_guarded_signals": len(context["signal_map"]),
        "fees_and_slippage": {
            "commission_per_side": fee_rate,
            "slippage_per_side": slippage,
            "round_trip_cost_bps": (2.0 * fee_rate + 2.0 * slippage) * 10_000.0,
        },
        "data_quality": context["data_quality"],
        "block_1_breakeven_isolation": block1,
        "block_2_macro_regime_filters": block2,
        "promotion_gate": {
            "profit_factor_strictly_above": 1.25,
            "positive_net_expectancy_required_in_all_five_walk_forward_periods": True,
            "positive_net_expectancy_required_in_independent_holdout": True,
            "minimum_trades_per_period_for_block_2": MIN_TRADES_PER_PERIOD,
            "insufficient_sample_is_not_a_pass": True,
            "drawdown_control_for_block_2": "Filtered max drawdown must not exceed the unfiltered Exit A reference for the same period.",
            "research_pass_only_requests_separate_risk_review": True,
            "live_trading_authorized": False,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="PR #74 research-only BE and regime audit.")
    parser.add_argument("--days", type=int, nargs="+", default=[180, 365])
    parser.add_argument("--symbol", default=SYMBOL_DEFAULT)
    parser.add_argument("--fee", type=float, default=DEFAULT_FEE_PER_SIDE)
    parser.add_argument("--slippage-bps", type=float, default=5.0)
    parser.add_argument("--out", default="pr74-audit-artifacts")
    args = parser.parse_args()
    if args.fee < 0 or args.slippage_bps < 0:
        parser.error("Taxas e slippage não podem ser negativos.")

    slippage = args.slippage_bps / 10_000.0
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "contract": {
            "scope": "PR #74 research-only; no order endpoints",
            "block_1": "1h GUARDED, SL 1 ATR, TP 2 ATR, BE off / +1 ATR / +1.5 ATR",
            "block_2": "1h Exit A BE off; EMA50>EMA200, ADX14>20, combined",
            "position_policy": "Sequential $20 capital, fixed $19 notional; Signal-Locked $19 per independent signal",
            "costs": "2 bps commission per side + 5 bps slippage per side = 14 bps round trip",
            "walk_forward": "5 chronological development periods plus separate final 20% holdout",
            "data_policy": "NO_IMPUTATION; 1h timestamp gaps split data and reset EMA/ADX/ATR warm-up",
            "minimum_trades_per_period": MIN_TRADES_PER_PERIOD,
            "live_trading_authorized": False,
        },
        "datasets": {},
        "automatic_history_expansion": {
            "evaluated": False,
            "attempted_windows_days": [],
        },
    }

    for days in sorted(set(args.days)):
        key = f"{days}d"
        try:
            candles = fetch_history(days, args.symbol)
            report["datasets"][key] = analyze_history(
                candles, days, args.symbol, args.fee, slippage
            )
            report["automatic_history_expansion"]["attempted_windows_days"].append(days)
        except Exception as exc:
            report["datasets"][key] = {
                "status": "FETCH_OR_ANALYSIS_FAILED",
                "requested_days": days,
                "symbol": args.symbol,
                "error": f"{type(exc).__name__}: {exc}",
                "live_trading_authorized": False,
            }

    base_365 = report["datasets"].get("365d")
    expansion_rule = None
    if base_365 and base_365.get("status") == "COMPLETED":
        expansion_rule = _needs_extended_history(base_365["block_2_macro_regime_filters"])
    report["automatic_history_expansion"]["evaluated"] = True
    report["automatic_history_expansion"]["trigger_evidence"] = expansion_rule

    if expansion_rule and expansion_rule["triggered"]:
        report["automatic_history_expansion"]["extended_history_triggered"] = True
        for days in (730, 1095):
            key = f"{days}d"
            try:
                candles = fetch_history(days, args.symbol)
                report["datasets"][key] = analyze_history(
                    candles, days, args.symbol, args.fee, slippage
                )
                report["automatic_history_expansion"]["attempted_windows_days"].append(days)
                extension_rule = _needs_extended_history(
                    report["datasets"][key]["block_2_macro_regime_filters"]
                )
                report["automatic_history_expansion"][f"{days}d_evidence"] = extension_rule
                if not extension_rule["triggered"]:
                    break
            except Exception as exc:
                report["datasets"][key] = {
                    "status": "FETCH_OR_ANALYSIS_FAILED",
                    "requested_days": days,
                    "symbol": args.symbol,
                    "error": f"{type(exc).__name__}: {exc}",
                    "live_trading_authorized": False,
                }
                report["automatic_history_expansion"][f"{days}d_error"] = (
                    f"{type(exc).__name__}: {exc}"
                )
                # Continue to the longer range after a failed shorter extension.
    else:
        report["automatic_history_expansion"]["extended_history_triggered"] = False

    output = out_dir / "pr74-summary.json"
    output.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
