"""Historical BTC Spot PAPER replay from chronological 1-minute OHLCV candles.

Only completed 5m/15m bars are visible to signal engines. The current 1m
bar contributes its OPEN as the simulated execution reference.
"""
from __future__ import annotations

from math import isfinite
from typing import Any

from paper_engine import PaperEngine
from paper_pipeline import run_paper_step
from paper_metrics import realized_fifo_metrics

MINUTE_MS = 60_000


def _valid_1m(rows: list[dict[str, Any]]) -> bool:
    if not isinstance(rows, list) or len(rows) < 2:
        return False
    previous = None
    for row in rows:
        if not isinstance(row, dict):
            return False
        try:
            ts = row["timestamp"]
            raw_ohlcv = [row[k] for k in ("open", "high", "low", "close", "volume")]
            # bool is an int in Python; reject it before float conversion so
            # True/False cannot silently become synthetic market prices/volume.
            if any(isinstance(value, bool) for value in raw_ohlcv):
                return False
            o, h, lo, c, v = (float(value) for value in raw_ohlcv)
        except (KeyError, TypeError, ValueError):
            return False
        if isinstance(ts, bool) or not isinstance(ts, int) or ts < 0:
            return False
        if previous is not None and ts <= previous:
            return False
        if not all(isfinite(x) for x in (o, h, lo, c, v)):
            return False
        if lo <= 0 or h < max(o, c, lo) or lo > min(o, c) or v < 0:
            return False
        previous = ts
    return True


def _aggregate(rows: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
    """Aggregate only complete, gap-free bars aligned to UTC epoch boundaries."""
    width = minutes * MINUTE_MS
    groups: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        bucket = (row["timestamp"] // width) * width
        groups.setdefault(bucket, []).append(row)
    result = []
    for bucket in sorted(groups):
        group = sorted(groups[bucket], key=lambda x: x["timestamp"])
        expected = [bucket + i * MINUTE_MS for i in range(minutes)]
        if len(group) != minutes or [x["timestamp"] for x in group] != expected:
            continue
        result.append({
            "timestamp": bucket,
            "open": float(group[0]["open"]),
            "high": max(float(x["high"]) for x in group),
            "low": min(float(x["low"]) for x in group),
            "close": float(group[-1]["close"]),
            "volume": sum(float(x["volume"]) for x in group),
        })
    return result



class _IncrementalAggregator:
    """Build complete UTC-aligned bars as 1m candles close, in O(n) time."""

    def __init__(self, minutes: int):
        self.minutes = minutes
        self.width = minutes * MINUTE_MS
        self.bucket = None
        self.rows: list[dict[str, Any]] = []
        self.completed: list[dict[str, Any]] = []

    def update(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        bucket = (row["timestamp"] // self.width) * self.width
        if bucket != self.bucket:
            self.bucket = bucket
            self.rows = []
        self.rows.append(row)
        expected_end = bucket + self.width - MINUTE_MS
        if row["timestamp"] == expected_end:
            expected = [bucket + i * MINUTE_MS for i in range(self.minutes)]
            if (len(self.rows) == self.minutes
                    and [x["timestamp"] for x in self.rows] == expected):
                group = self.rows
                self.completed.append({
                    "timestamp": bucket,
                    "open": float(group[0]["open"]),
                    "high": max(float(x["high"]) for x in group),
                    "low": min(float(x["low"]) for x in group),
                    "close": float(group[-1]["close"]),
                    "volume": sum(float(x["volume"]) for x in group),
                })
        return self.completed

def run_historical_paper_backtest(
    candles_1m: list[dict[str, Any]],
    *,
    initial_usd: float = 100.0,
    initial_btc: float = 0.0,
    buy_quote_usd: float = 20.0,
    fee_rate: float = 0.0002,
    slippage_rate: float = 0.0005,
    trade_start_timestamp: int | None = None,
) -> dict[str, Any]:
    """Replay a 1m history without exposing future candles to decision engines.

    When trade_start_timestamp is supplied, earlier candles are warmup-only:
    they build closed 5m/15m indicator context but cannot trigger PAPER fills.
    """
    if not _valid_1m(candles_1m):
        return {"status": "REJECTED", "reason": "invalid_or_nonchronological_1m_data"}
    if trade_start_timestamp is not None:
        if (isinstance(trade_start_timestamp, bool)
                or not isinstance(trade_start_timestamp, int)
                or trade_start_timestamp not in {row["timestamp"] for row in candles_1m}):
            return {"status": "REJECTED", "reason": "invalid_trade_start_timestamp"}
    try:
        paper = PaperEngine(
            initial_usd=initial_usd, initial_btc=initial_btc,
            fee_rate=fee_rate, slippage_rate=slippage_rate,
        )
    except (TypeError, ValueError):
        return {"status": "REJECTED", "reason": "invalid_initial_portfolio_or_costs"}

    equity_curve = []
    processed = skipped = 0
    last_signal_5m_timestamp = None
    aggregator_5m = _IncrementalAggregator(5)
    aggregator_15m = _IncrementalAggregator(15)

    for index in range(1, len(candles_1m)):
        current = candles_1m[index]
        # Mark portfolio equity on every 1m bar, including bars without a
        # new decision. This captures drawdown between signal timestamps.
        mark_open = float(current["open"])
        if trade_start_timestamp is None or current["timestamp"] >= trade_start_timestamp:
            equity_curve.append({
                "timestamp": current["timestamp"],
                "equity_usd": paper.usd_balance + paper.btc_balance * mark_open,
            })
        # Current bar is used only for its OPEN. All signal data must have
        # closed no later than this timestamp.
        # The immediately preceding 1m candle is now closed. Aggregate it
        # once; never rebuild the entire history on every replay iteration.
        newly_closed = candles_1m[index - 1]
        if newly_closed["timestamp"] + MINUTE_MS <= current["timestamp"]:
            bars_5m = aggregator_5m.update(newly_closed)
            bars_15m = aggregator_15m.update(newly_closed)
        else:
            bars_5m = aggregator_5m.completed
            bars_15m = aggregator_15m.completed
        if len(bars_5m) < 12 or len(bars_15m) < 30:
            skipped += 1
            continue
        # Warmup history may populate indicators, but no decision or fill is
        # allowed until the explicit out-of-sample start timestamp.
        if trade_start_timestamp is not None and current["timestamp"] < trade_start_timestamp:
            skipped += 1
            continue
        latest_5m = bars_5m[-1]["timestamp"]
        if latest_5m == last_signal_5m_timestamp:
            skipped += 1
            continue
        last_signal_5m_timestamp = latest_5m

        result = run_paper_step(
            paper=paper,
            candles_5m=bars_5m,
            candles_15m=bars_15m,
            next_1m_open=float(current["open"]),
            execution_timestamp=current["timestamp"],
            buy_quote_usd=buy_quote_usd,
            fee_rate_per_side=fee_rate,
            slippage_rate_per_side=slippage_rate,
        )
        if result.get("status") == "REJECTED":
            skipped += 1
            continue
        processed += 1
        # Reflect fills and their fees at the same execution-bar mark.
        if equity_curve and equity_curve[-1]["timestamp"] == current["timestamp"]:
            equity_curve[-1]["equity_usd"] = (
                paper.usd_balance + paper.btc_balance * mark_open
            )

    final_price = float(candles_1m[-1]["close"])
    final_equity = paper.usd_balance + paper.btc_balance * final_price
    equity_curve.append({
        "timestamp": candles_1m[-1]["timestamp"] + MINUTE_MS,
        "equity_usd": final_equity,
    })
    if trade_start_timestamp is None:
        initial_mark_price = float(candles_1m[0]["close"])
    else:
        trade_start_index = next(
            i for i, row in enumerate(candles_1m)
            if row["timestamp"] == trade_start_timestamp
        )
        initial_mark_price = float(candles_1m[trade_start_index]["open"])
    initial_equity = float(initial_usd) + float(initial_btc) * initial_mark_price
    peak = initial_equity
    max_drawdown = 0.0
    for point in equity_curve:
        peak = max(peak, point["equity_usd"])
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - point["equity_usd"]) / peak)

    fills = paper.ledger
    buys = sum(1 for x in fills if x["action"] == "BUY")
    sells = sum(1 for x in fills if x["action"] == "SELL")
    total_fees = sum(float(x["fee_usd"]) for x in fills)
    realized_metrics = realized_fifo_metrics(fills, initial_btc=initial_btc)
    net_pnl = final_equity - initial_equity
    return {
        "status": "COMPLETED",
        "mode": "PAPER_BACKTEST",
        "initial_equity_usd": initial_equity,
        "final_equity_usd": final_equity,
        "net_pnl_usd": net_pnl,
        "net_return_pct": net_pnl / initial_equity * 100.0 if initial_equity > 0 else None,
        "max_drawdown_pct": max_drawdown * 100.0,
        "total_fees_usd": total_fees,
        "buy_fills": buys,
        "sell_fills": sells,
        "realized_sell_portions": realized_metrics.get("realized_trade_count"),
        "realized_net_pnl_usd": realized_metrics.get("realized_net_pnl_usd"),
        "profit_factor": realized_metrics.get("profit_factor"),
        "realized_metrics_status": realized_metrics.get("status"),
        "realized_metrics_reason": realized_metrics.get("reason"),
        "processed_decision_steps": processed,
        "skipped_steps": skipped,
        "final_usd_balance": paper.usd_balance,
        "final_btc_balance": paper.btc_balance,
        "equity_curve": equity_curve,
        "ledger": fills,
        "decision_history": paper.decision_history,
        "decision_event_count": len(paper.decision_history),
        "limitations": [
            "Profit Factor and realized sell-portion count are calculated from FIFO-matched sells; open inventory remains marked-to-market separately.",
            "Warmup candles before trade_start_timestamp build indicator context only and are excluded from OOS equity and drawdown metrics.",
            "This replay does not perform walk-forward or frozen holdout splitting.",
            "Results depend on the completeness and timestamp convention of the supplied 1m data.",
        ],
    }
