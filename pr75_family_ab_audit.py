"""PR #75 Delivery 2: independent A/B family research, WF and holdout audit.

Research-only. This module does not import live_trader, place orders, or alter
live execution. Each venue/timeframe and every data-gap segment is isolated.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pine_scalping_strategy import _ema, _indicators
from pine_trend_cont_guarded_strategy import signal_at as guarded_signal_at

MIN_WARMUP_BARS = 210
MIN_TRADES_PER_PERIOD = 20
HORIZONS = (1, 3, 6, 12)
FEE_PER_SIDE = 0.0002
SLIPPAGE_PER_SIDE = 0.0005
NOTIONAL_USD = 19.0
INITIAL_EQUITY_USD = 20.0

PERIOD_NAMES = ("WF_1", "WF_2", "WF_3", "WF_4", "WF_5", "HOLDOUT_20")

VARIANTS = {
    "GUARDED_CTRL": {"family": "GUARDED", "stop_atr": 1.0, "target_atr": 2.0, "exit": "FIXED"},
    "MEAN_REV_CTRL": {"family": "MEAN_REV_TREND", "stop_atr": 1.0, "target_atr": 2.0, "exit": "FIXED"},
    "VOL_SQUEEZE_CTRL": {"family": "VOL_SQUEEZE_BREAKOUT", "stop_atr": 1.0, "target_atr": 2.0, "exit": "FIXED"},
    "MEAN_REV_A1": {"family": "MEAN_REV_TREND", "stop_atr": 1.2, "target_atr": None, "exit": "EMA20_NEXT_OPEN"},
    "MEAN_REV_A2": {"family": "MEAN_REV_TREND", "stop_atr": 1.2, "target_atr": 1.5, "exit": "FIXED"},
    "VOL_SQUEEZE_B": {"family": "VOL_SQUEEZE_BREAKOUT", "stop_atr": 1.5, "target_atr": None, "exit": "TRAILING_2_ATR"},
}


def _iso_ms(value: int) -> str:
    return datetime.fromtimestamp(value / 1000.0, tz=timezone.utc).isoformat()


def _segments(candles: list[list[Any]], interval_ms: int) -> list[tuple[int, int]]:
    if not candles:
        return []
    result: list[tuple[int, int]] = []
    start = 0
    for index in range(1, len(candles)):
        if int(candles[index][0]) - int(candles[index - 1][0]) != interval_ms:
            result.append((start, index))
            start = index
    result.append((start, len(candles)))
    return result


def _rolling_bollinger(closes: list[float], period: int = 20) -> tuple[list[float | None], list[float | None]]:
    lower: list[float | None] = [None] * len(closes)
    width: list[float | None] = [None] * len(closes)
    for index in range(period - 1, len(closes)):
        window = closes[index - period + 1:index + 1]
        mean = sum(window) / period
        variance = sum((value - mean) ** 2 for value in window) / period
        deviation = math.sqrt(max(0.0, variance))
        lower[index] = mean - 2.0 * deviation
        width[index] = (4.0 * deviation / mean) if mean > 0 else None
    return lower, width


def _nearest_rank_25(values: list[float]) -> float:
    if len(values) != 100:
        raise ValueError("O percentil de squeeze exige exatamente 100 observações anteriores.")
    return sorted(values)[24]


def _build_indicators(candles: list[list[Any]]) -> dict[str, list[Any]]:
    base = _indicators(candles)
    closes = [float(row[4]) for row in candles]
    volumes = [float(row[5]) for row in candles]
    lower, width = _rolling_bollinger(closes, 20)
    ema20 = _ema(closes, 20)
    volume_sma_prior: list[float | None] = [None] * len(candles)
    donchian_prior: list[float | None] = [None] * len(candles)
    for index in range(20, len(candles)):
        volume_sma_prior[index] = sum(volumes[index - 20:index]) / 20.0
        donchian_prior[index] = max(float(row[2]) for row in candles[index - 20:index])
    return {
        **base,
        "bb_lower": lower,
        "bb_width": width,
        "ema20": ema20,
        "volume_sma_prior20": volume_sma_prior,
        "donchian_high_prior20": donchian_prior,
    }


def _generate_signals(
    candles: list[list[Any]], indicators: dict[str, list[Any]]
) -> dict[str, dict[int, dict[str, Any]]]:
    signals: dict[str, dict[int, dict[str, Any]]] = {
        "GUARDED": {}, "MEAN_REV_TREND": {}, "VOL_SQUEEZE_BREAKOUT": {},
    }
    count = len(candles)
    for index in range(MIN_WARMUP_BARS, count - 1):
        atr = indicators["atr"][index]
        if atr is None or float(atr) <= 0:
            continue

        guarded = guarded_signal_at(candles, indicators, index)
        if guarded is not None and float(guarded.get("atr", 0.0)) > 0:
            signals["GUARDED"][index] = {
                "atr": float(guarded["atr"]),
                "setup_type": guarded.get("setup_type", "GUARDED"),
            }

        prev = index - 1
        required_a = (
            indicators["ema_200"][index],
            indicators["bb_lower"][prev],
            indicators["rsi"][prev],
            indicators["bb_lower"][index],
        )
        if all(value is not None for value in required_a):
            close = float(candles[index][4])
            open_price = float(candles[index][1])
            previous_close = float(candles[prev][4])
            regime_ok = close > float(indicators["ema_200"][index])
            oversold_previous = (
                previous_close < float(indicators["bb_lower"][prev])
                and float(indicators["rsi"][prev]) < 35.0
            )
            confirmation = (
                close > open_price
                or close > float(indicators["bb_lower"][index])
            )
            if regime_ok and oversold_previous and confirmation:
                signals["MEAN_REV_TREND"][index] = {
                    "atr": float(atr),
                    "setup_type": "PRIOR_OVERSOLD_PLUS_CURRENT_CONFIRMATION",
                }

        squeeze_index = prev
        width_previous = indicators["bb_width"][squeeze_index]
        adx_now, adx_previous = indicators["adx_14"][index], indicators["adx_14"][prev]
        volume_average = indicators["volume_sma_prior20"][index]
        donchian = indicators["donchian_high_prior20"][index]
        if (
            width_previous is not None
            and adx_now is not None
            and adx_previous is not None
            and volume_average is not None
            and donchian is not None
            and index >= 121
        ):
            prior_widths = indicators["bb_width"][squeeze_index - 100:squeeze_index]
            if len(prior_widths) == 100 and all(value is not None for value in prior_widths):
                squeeze_threshold = _nearest_rank_25([float(value) for value in prior_widths])
                squeeze_ok = float(width_previous) <= squeeze_threshold
                adx_rising = float(adx_now) > float(adx_previous)
                breakout = float(candles[index][4]) > float(donchian)
                volume_ok = float(candles[index][5]) >= 1.2 * float(volume_average)
                if squeeze_ok and adx_rising and breakout and volume_ok:
                    signals["VOL_SQUEEZE_BREAKOUT"][index] = {
                        "atr": float(atr),
                        "setup_type": "LAGGED_SQUEEZE_ADX_DONCHIAN_VOLUME_BREAKOUT",
                        "prior_squeeze_width": float(width_previous),
                        "prior_100_width_p25": squeeze_threshold,
                    }
    return signals


def _net_close(close: float, entry: float, quantity: float) -> tuple[bool, float]:
    exit_fill = close * (1.0 - SLIPPAGE_PER_SIDE)
    exit_quote = exit_fill * quantity
    entry_fee = NOTIONAL_USD * FEE_PER_SIDE
    net = (exit_fill - entry) * quantity - entry_fee - exit_quote * FEE_PER_SIDE
    return net > 0.0, net


def _signal_horizon_metrics(
    post_entry: list[list[Any]], entry_price: float, atr: float, horizon: int
) -> dict[str, Any] | None:
    if len(post_entry) < horizon:
        return None
    window = post_entry[:horizon]
    quantity = NOTIONAL_USD / entry_price
    lows = [float(row[3]) for row in window]
    highs = [float(row[2]) for row in window]
    mae = max(0.0, (entry_price - min(lows)) / atr)
    mfe = max(0.0, (max(highs) - entry_price) / atr)
    first_positive = None
    first_stop = None
    close_pnls: list[float] = []
    for offset, candle in enumerate(window, start=1):
        is_positive, net = _net_close(float(candle[4]), entry_price, quantity)
        close_pnls.append(net)
        if is_positive and first_positive is None:
            first_positive = offset
        if float(candle[3]) <= entry_price - atr and first_stop is None:
            first_stop = offset
    recovery = (
        first_positive
        if first_positive is not None
        and (first_stop is None or first_positive < first_stop)
        else None
    )
    mae_before_recovery = (
        max(0.0, (entry_price - min(lows[:recovery])) / atr)
        if recovery is not None else None
    )
    events = []
    if first_stop is not None:
        events.append((first_stop, 0, "COMMON_SL_1ATR"))
    if recovery is not None:
        events.append((recovery, 1, "NET_POSITIVE_CLOSE"))
    first_event = min(events) if events else None
    return {
        "mae_atr": mae,
        "mfe_atr": mfe,
        "first_candle_close_negative_gross": float(window[0][4]) < entry_price,
        "first_candle_close_negative_net": close_pnls[0] <= 0.0,
        "recovered_to_net_profit": recovery is not None,
        "first_net_positive_close_candles": recovery,
        "first_common_stop_hit_candles": first_stop,
        "mae_before_first_net_recovery_atr": mae_before_recovery,
        "first_event": first_event[2] if first_event else "NONE_WITHIN_WINDOW",
    }


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    values = sorted(values)
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2.0


def _aggregate_telemetry(rows: list[dict[str, Any]], horizon: int) -> dict[str, Any]:
    items = [row[f"h{horizon}"] for row in rows if row.get(f"h{horizon}") is not None]
    n = len(items)
    maes = [float(item["mae_atr"]) for item in items]
    mfes = [float(item["mfe_atr"]) for item in items]
    recovery_mae = [
        float(item["mae_before_first_net_recovery_atr"])
        for item in items if item["mae_before_first_net_recovery_atr"] is not None
    ]
    recoveries = [item for item in items if item["recovered_to_net_profit"]]
    return {
        "complete_window_sample_count": n,
        "truncated_window_count": len(rows) - n,
        "mae_atr_mean": _mean(maes),
        "mae_atr_median": _median(maes),
        "mfe_atr_mean": _mean(mfes),
        "mfe_atr_median": _median(mfes),
        "pct_first_candle_close_negative_gross": (
            sum(item["first_candle_close_negative_gross"] for item in items) / n * 100.0 if n else None
        ),
        "pct_first_candle_close_negative_net": (
            sum(item["first_candle_close_negative_net"] for item in items) / n * 100.0 if n else None
        ),
        "recovery_count": len(recoveries),
        "pct_recovered_to_net_profit": len(recoveries) / n * 100.0 if n else None,
        "mae_before_recovery_atr_mean": _mean(recovery_mae),
        "time_to_net_positive_close_mean": _mean([
            float(item["first_net_positive_close_candles"])
            for item in items if item["first_net_positive_close_candles"] is not None
        ]),
        "time_to_common_stop_mean": _mean([
            float(item["first_common_stop_hit_candles"])
            for item in items if item["first_common_stop_hit_candles"] is not None
        ]),
        "first_event_counts": dict(Counter(item["first_event"] for item in items)),
    }


def _close_trade(
    position: dict[str, Any], raw_exit: float, reason: str, exit_index: int,
    candles: list[list[Any]], global_offset: int,
) -> dict[str, Any]:
    exit_fill = raw_exit * (1.0 - SLIPPAGE_PER_SIDE)
    quantity = position["quantity"]
    exit_quote = exit_fill * quantity
    gross = (exit_fill - position["entry_fill"]) * quantity
    fees = position["entry_fee"] + exit_quote * FEE_PER_SIDE
    net = gross - fees
    entry_global = global_offset + position["entry_index"]
    exit_global = global_offset + exit_index
    return {
        "variant": position["variant"],
        "family": position["family"],
        "signal_time_utc": _iso_ms(int(candles[position["signal_index"]][0])),
        "entry_time_utc": _iso_ms(int(candles[position["entry_index"]][0])),
        "exit_time_utc": _iso_ms(int(candles[exit_index][0])),
        "entry_price_with_slippage": position["entry_fill"],
        "exit_raw_price": raw_exit,
        "exit_fill_after_slippage": exit_fill,
        "signal_atr": position["atr"],
        "initial_stop": position["initial_stop"],
        "target": position["target"],
        "quantity_btc": quantity,
        "gross_pnl_usd": gross,
        "fees_usd": fees,
        "net_pnl_usd": net,
        "net_return_pct_on_fixed_notional": net / NOTIONAL_USD * 100.0,
        "bars_held": exit_global - entry_global + 1,
        "exit_reason": reason,
    }


def _open_position(
    variant: str, family: str, signal_index: int, entry_index: int,
    signal: dict[str, Any], entry_open: float,
) -> dict[str, Any]:
    atr = float(signal["atr"])
    fill = entry_open * (1.0 + SLIPPAGE_PER_SIDE)
    stop_mult = float(VARIANTS[variant]["stop_atr"])
    target_mult = VARIANTS[variant]["target_atr"]
    return {
        "variant": variant,
        "family": family,
        "signal_index": signal_index,
        "entry_index": entry_index,
        "entry_fill": fill,
        "quantity": NOTIONAL_USD / fill,
        "entry_fee": NOTIONAL_USD * FEE_PER_SIDE,
        "atr": atr,
        "initial_stop": fill - stop_mult * atr,
        "active_stop": fill - stop_mult * atr,
        "target": fill + float(target_mult) * atr if target_mult is not None else None,
        "highest_high": fill,
        "ema_exit_pending": False,
    }


def _backtest_segment(
    candles: list[list[Any]], indicators: dict[str, list[Any]],
    signals: dict[str, dict[int, dict[str, Any]]], variant: str,
    start: int, end: int, global_offset: int,
) -> list[dict[str, Any]]:
    family = str(VARIANTS[variant]["family"])
    family_signals = signals[family]
    trades: list[dict[str, Any]] = []
    position: dict[str, Any] | None = None
    pending_entry: tuple[int, dict[str, Any]] | None = None

    for index in range(start, end):
        candle = candles[index]
        open_price, high, low, close = map(float, (candle[1], candle[2], candle[3], candle[4]))

        if pending_entry is not None:
            signal_index, signal = pending_entry
            position = _open_position(
                variant, family, signal_index, index, signal, open_price
            )
            pending_entry = None

        if position is not None:
            stop = float(position["active_stop"])
            target = position["target"]
            exit_raw = None
            exit_reason = None

            if position["ema_exit_pending"]:
                # A resting stop wins a gap-through-stop at the same next open.
                if open_price <= stop:
                    exit_raw, exit_reason = open_price, "STOP_GAP_STOP_FIRST"
                else:
                    exit_raw, exit_reason = open_price, "EMA20_SIGNAL_NEXT_OPEN"
            elif open_price <= stop:
                exit_raw, exit_reason = open_price, "STOP_GAP"
            elif target is not None and open_price >= float(target):
                exit_raw, exit_reason = open_price, "TARGET_GAP"
            else:
                stop_hit = low <= stop
                target_hit = target is not None and high >= float(target)
                if stop_hit and target_hit:
                    exit_raw, exit_reason = stop, "STOP_FIRST_SAME_CANDLE"
                elif stop_hit:
                    exit_raw, exit_reason = stop, "STOP_TOUCH"
                elif target_hit:
                    exit_raw, exit_reason = float(target), "TARGET_TOUCH"

            if exit_raw is not None:
                trades.append(_close_trade(
                    position, float(exit_raw), str(exit_reason), index, candles, global_offset
                ))
                position = None
            else:
                if variant == "VOL_SQUEEZE_B":
                    position["highest_high"] = max(float(position["highest_high"]), high)
                    trail = float(position["highest_high"]) - 2.0 * float(position["atr"])
                    position["active_stop"] = max(float(position["initial_stop"]), trail)
                elif variant == "MEAN_REV_A1":
                    ema20 = indicators["ema20"][index]
                    if ema20 is not None and high >= float(ema20):
                        # The completed candle schedules a market exit for the next open.
                        position["ema_exit_pending"] = True

        # Entry signals are evaluated at this completed candle's close and filled
        # at the next candle open; signals are ignored while another trade is open.
        if position is None and index in family_signals and index + 1 < end:
            pending_entry = (index, family_signals[index])

    # Do not carry a position across a data gap or WF/holdout boundary.
    if position is not None:
        last_index = end - 1
        trades.append(_close_trade(
            position, float(candles[last_index][4]), "PERIOD_OR_SEGMENT_END",
            last_index, candles, global_offset
        ))
    return trades


def _trade_metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    nets = [float(trade["net_pnl_usd"]) for trade in trades]
    wins = [value for value in nets if value > 0]
    losses = [value for value in nets if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    equity = INITIAL_EQUITY_USD
    peak = equity
    max_dd = 0.0
    max_dd_pct = 0.0
    for value in nets:
        equity += value
        peak = max(peak, equity)
        drawdown = peak - equity
        max_dd = max(max_dd, drawdown)
        if peak > 0:
            max_dd_pct = max(max_dd_pct, drawdown / peak * 100.0)
    pf = gross_profit / gross_loss if gross_loss > 0 else None
    return {
        "trade_count": len(trades),
        "net_profit_usd": sum(nets),
        "gross_profit_usd": gross_profit,
        "gross_loss_usd": gross_loss,
        "profit_factor": pf,
        "profit_factor_unbounded_no_losses": bool(gross_profit > 0 and gross_loss == 0),
        "win_rate_pct": len(wins) / len(trades) * 100.0 if trades else None,
        "expectancy_net_usd_per_trade": _mean(nets),
        "mean_net_return_pct_per_trade": _mean([
            float(trade["net_return_pct_on_fixed_notional"]) for trade in trades
        ]),
        "max_drawdown_usd": max_dd,
        "max_drawdown_pct_of_peak_equity": max_dd_pct,
        "ending_equity_usd": equity,
        "total_return_pct_on_initial_20_usd": (
            (equity - INITIAL_EQUITY_USD) / INITIAL_EQUITY_USD * 100.0
        ),
        "mean_bars_held": _mean([float(trade["bars_held"]) for trade in trades]),
    }


def _windows(candle_count: int) -> list[dict[str, Any]]:
    development_end = int(candle_count * 0.8)
    boundaries = [int(round(index * development_end / 5.0)) for index in range(6)]
    result = []
    for index in range(5):
        result.append({
            "name": f"WF_{index + 1}",
            "start_index": boundaries[index],
            "end_index": boundaries[index + 1],
            "role": "OUT_OF_SAMPLE_WALK_FORWARD_PERIOD",
        })
    result.append({
        "name": "HOLDOUT_20",
        "start_index": development_end,
        "end_index": candle_count,
        "role": "INDEPENDENT_FINAL_HOLDOUT",
    })
    return result


def _flatten_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("no_rows\n", encoding="utf-8")
        return
    flattened = []
    for row in rows:
        item = {}
        for key, value in row.items():
            if isinstance(value, dict):
                for subkey, subvalue in value.items():
                    item[f"{key}_{subkey}"] = (
                        json.dumps(subvalue, separators=(",", ":"))
                        if isinstance(subvalue, (list, dict)) else subvalue
                    )
            else:
                item[key] = value
        flattened.append(item)
    fields = sorted({key for row in flattened for key in row})
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(flattened)


def run_family_audit(
    candles: list[list[Any]], interval: str, dataset_key: str, out_dir: Path,
    dataset_status: str = "COMPLETED",
) -> dict[str, Any]:
    """Evaluate common-geometry controls and native exits on isolated WF/holdout windows."""
    interval_ms = {"1h": 3_600_000, "4h": 14_400_000}.get(interval)
    if interval_ms is None:
        raise ValueError(f"Intervalo não suportado: {interval}")
    out_dir.mkdir(parents=True, exist_ok=True)
    windows = _windows(len(candles))
    segments = _segments(candles, interval_ms)
    prepared = []
    for segment_number, (seg_start, seg_end) in enumerate(segments, start=1):
        segment = candles[seg_start:seg_end]
        if len(segment) <= MIN_WARMUP_BARS + 1:
            prepared.append({
                "segment_number": segment_number, "start": seg_start, "end": seg_end,
                "candles": segment, "indicators": None, "signals": None,
            })
            continue
        indicators = _build_indicators(segment)
        signals = _generate_signals(segment, indicators)
        prepared.append({
            "segment_number": segment_number, "start": seg_start, "end": seg_end,
            "candles": segment, "indicators": indicators, "signals": signals,
        })

    telemetry_rows: list[dict[str, Any]] = []
    trade_rows: list[dict[str, Any]] = []
    telemetry_by_period: dict[str, Any] = {}
    signal_counts: dict[str, dict[str, int]] = {}
    scorecards: dict[str, Any] = {}
    scorecard_rows: list[dict[str, Any]] = []

    for window in windows:
        wstart, wend = int(window["start_index"]), int(window["end_index"])
        period_rows: dict[str, list[dict[str, Any]]] = {
            "GUARDED": [], "MEAN_REV_TREND": [], "VOL_SQUEEZE_BREAKOUT": [],
        }
        period_trades: dict[str, list[dict[str, Any]]] = {name: [] for name in VARIANTS}
        period_signal_counts = {name: 0 for name in period_rows}

        for item in prepared:
            if item["indicators"] is None:
                continue
            seg_start, seg_end = item["start"], item["end"]
            local_start = max(0, wstart - seg_start)
            local_end = min(seg_end - seg_start, wend - seg_start)
            if local_end - local_start <= 1:
                continue
            seg = item["candles"]
            indicators = item["indicators"]
            signals = item["signals"]

            for family in period_rows:
                family_map = signals[family]
                for local_signal_index, signal in family_map.items():
                    if local_start <= local_signal_index < local_end - 1:
                        entry_index = local_signal_index + 1
                        entry_open = float(seg[entry_index][1])
                        entry_fill = entry_open * (1.0 + SLIPPAGE_PER_SIDE)
                        atr = float(signal["atr"])
                        post = seg[entry_index:local_end]
                        row = {
                            "dataset": dataset_key,
                            "interval": interval,
                            "period": window["name"],
                            "family": family,
                            "signal_time_utc": _iso_ms(int(seg[local_signal_index][0])),
                            "entry_time_utc": _iso_ms(int(seg[entry_index][0])),
                            "entry_fill": entry_fill,
                            "signal_atr": atr,
                            "setup_type": signal.get("setup_type"),
                        }
                        for horizon in HORIZONS:
                            row[f"h{horizon}"] = _signal_horizon_metrics(
                                post, entry_fill, atr, horizon
                            )
                        period_rows[family].append(row)
                        period_signal_counts[family] += 1
                        telemetry_rows.append(row)

            for variant in VARIANTS:
                trades = _backtest_segment(
                    seg, indicators, signals, variant,
                    local_start, local_end, seg_start,
                )
                for trade in trades:
                    trade.update({
                        "dataset": dataset_key,
                        "interval": interval,
                        "period": window["name"],
                        "segment": item["segment_number"],
                    })
                period_trades[variant].extend(trades)
                trade_rows.extend(trades)

        telemetry_by_period[window["name"]] = {
            family: {
                "signal_count": len(period_rows[family]),
                "horizons": {
                    str(h): _aggregate_telemetry(period_rows[family], h)
                    for h in HORIZONS
                },
            }
            for family in period_rows
        }
        signal_counts[window["name"]] = period_signal_counts

        for variant, trades in period_trades.items():
            metrics = _trade_metrics(trades)
            scorecard_rows.append({
                "dataset": dataset_key,
                "interval": interval,
                "period": window["name"],
                "variant": variant,
                "category": "CONTROL" if variant.endswith("_CTRL") else "NATIVE_EXIT",
                **metrics,
            })
            scorecards.setdefault(variant, {"periods": {}})
            scorecards[variant]["periods"][window["name"]] = metrics

    for variant, scorecard in scorecards.items():
        period_metrics = [scorecard["periods"][name] for name in PERIOD_NAMES]
        insufficient = any(
            metrics["trade_count"] < MIN_TRADES_PER_PERIOD
            for metrics in period_metrics
        )
        core_pass = all(
            (
                metrics["profit_factor_unbounded_no_losses"]
                or (
                    metrics["profit_factor"] is not None
                    and metrics["profit_factor"] > 1.25
                )
            )
            and metrics["expectancy_net_usd_per_trade"] is not None
            and metrics["expectancy_net_usd_per_trade"] > 0.0
            for metrics in period_metrics
        )
        if dataset_status != "COMPLETED":
            status = "DATASET_INTEGRITY_REVIEW"
        elif insufficient:
            status = "INSUFFICIENT_SAMPLE"
        elif not core_pass:
            status = "REJECTED"
        else:
            # The specification requires controlled drawdown but gives no numeric
            # ceiling; publish the measured drawdown and leave this final gate open.
            status = "PENDING_DRAWDOWN_THRESHOLD"
        scorecard["status"] = status
        scorecard["minimum_trades_each_period"] = MIN_TRADES_PER_PERIOD
        scorecard["core_pf_expectancy_passed"] = core_pass
        scorecard["drawdown_gate"] = "NOT_AUTOMATED_NO_NUMERIC_LIMIT_SPECIFIED"
        scorecard["promotion_approved"] = False

    overall_telemetry = {
        family: {
            "signal_count": sum(
                telemetry_by_period[name][family]["signal_count"] for name in PERIOD_NAMES
            ),
            "horizons": {
                str(h): _aggregate_telemetry(
                    [row for row in telemetry_rows if row["family"] == family], h
                )
                for h in HORIZONS
            },
        }
        for family in ("GUARDED", "MEAN_REV_TREND", "VOL_SQUEEZE_BREAKOUT")
    }
    for row in scorecard_rows:
        row["variant_gate_status"] = scorecards[row["variant"]]["status"]

    report = {
        "delivery": "PR #75 Delivery 2 — Family A/B controls, native exits, MAE/MFE, 5 WF periods and independent 20% holdout",
        "dataset": dataset_key,
        "interval": interval,
        "dataset_status": dataset_status,
        "candles": len(candles),
        "split": {
            "method": "Chronological 80% development split into five equal consecutive evaluation windows; final 20% is untouched independent holdout.",
            "walk_forward_periods": windows[:5],
            "independent_holdout": windows[5],
            "periods_are_evaluated_without_open_positions_carried_between_periods": True,
            "signals_in_each_period_fill_at_next_open_inside_that_period": True,
            "indicator_history_before_each_period_is_used_only_for_warmup_and_past_context": True,
        },
        "definitions": {
            "common_controls": {
                "GUARDED_CTRL": "Frozen GUARDED signal; SL 1.0 ATR / TP 2.0 ATR; BE off.",
                "MEAN_REV_CTRL": "Close above EMA200; prior closed candle below its BB(20,2) lower band and RSI14 <35; current closed candle bullish OR closes above its current lower band; entry next open.",
                "VOL_SQUEEZE_CTRL": "Same lagged squeeze/ADX/Donchian/volume signal as Family B; SL 1.0 ATR / TP 2.0 ATR; BE off.",
            },
            "native_exits": {
                "MEAN_REV_A1": "SL 1.2 ATR; a completed post-entry candle whose high touches EMA20 schedules market exit at the next candle open; stop remains active and wins a same-candle/gap ambiguity.",
                "MEAN_REV_A2": "SL 1.2 ATR / TP 1.5 ATR; stop-first on same-candle OHLC ambiguity.",
                "VOL_SQUEEZE_B": "Initial SL 1.5 ATR; trailing stop = max(initial stop, highest high observed through the prior completed candle - 2.0 x entry ATR); the newly computed trail applies only to the next candle; no fixed TP.",
            },
            "VOL_SQUEEZE_SIGNAL_LAG": "The immediately prior completed candle's BB width is tested against the nearest-rank 25th percentile of the 100 widths immediately before that squeeze candle. Current breakout candle must have rising ADX14, close above the prior 20-candle Donchian high, and volume >=1.2 x the prior 20-candle volume average. Current breakout candle is excluded from squeeze percentile, Donchian and volume baseline.",
            "MEAN_REV_CONFIRMATION": "Oversold trigger is candle i-1; regime and confirmation are evaluated only on completed candle i; order fill is candle i+1 open.",
            "bollinger_standard_deviation": "Population standard deviation (ddof=0), 20 completed closes, 2.0 deviations.",
        },
        "execution_and_costs": {
            "long_only": True,
            "one_position_per_variant_per_period_and_continuous_segment": True,
            "entry_fill": "next candle open x (1 + 0.0005)",
            "exit_fill": "exit reference price x (1 - 0.0005)",
            "commission_per_side": FEE_PER_SIDE,
            "slippage_per_side": SLIPPAGE_PER_SIDE,
            "round_trip_cost_bps_at_flat_price": 14.0,
            "fixed_trade_notional_usd": NOTIONAL_USD,
            "starting_equity_for_drawdown_usd": INITIAL_EQUITY_USD,
            "breakeven": "disabled",
            "same_candle_stop_target_ambiguity": "STOP_FIRST",
            "position_across_data_gaps": "FORBIDDEN",
            "position_across_wf_or_holdout_boundaries": "FORBIDDEN; open position is liquidated at final completed candle close with exit slippage and fees.",
        },
        "data_integrity": {
            "policy": "NO_IMPUTATION",
            "warmup_bars_after_each_gap": MIN_WARMUP_BARS,
            "indicators_reinitialized_after_each_gap": True,
            "datasets_or_venues_concatenated": False,
            "continuous_segment_count": len(segments),
        },
        "signal_counts_by_period": signal_counts,
        "mae_mfe_by_period": telemetry_by_period,
        "mae_mfe_overall_by_signal_family": overall_telemetry,
        "scorecards": scorecards,
        "approval_rule": {
            "minimum_completed_trades": MIN_TRADES_PER_PERIOD,
            "required_periods": list(PERIOD_NAMES),
            "profit_factor_strictly_greater_than": 1.25,
            "net_expectancy_strictly_positive": True,
            "drawdown_control_required": True,
            "drawdown_threshold": None,
            "drawdown_note": "No numeric maximum drawdown was specified in the approved protocol. Actual max drawdown in USD and percentage is reported for every period; no variant is auto-approved until an explicit ceiling is defined.",
        },
        "artifacts": {
            "telemetry_csv": f"{dataset_key}_family_ab_mae_mfe.csv",
            "trades_csv": f"{dataset_key}_family_ab_trades.csv",
            "scorecard_csv": f"{dataset_key}_family_ab_scorecard.csv",
        },
    }
    _flatten_csv(out_dir / report["artifacts"]["telemetry_csv"], telemetry_rows)
    _flatten_csv(out_dir / report["artifacts"]["trades_csv"], trade_rows)
    _flatten_csv(out_dir / report["artifacts"]["scorecard_csv"], scorecard_rows)
    return report
