"""Offline comparison of BTC 1M Pro, BNF Elastic and Turtle on Binance.US candles.
Uses public OHLCV only; no private endpoints or order methods are called.
"""
import argparse
import json
import time
from datetime import datetime, timezone
import ccxt
import bnf_elastic
import btc_1m_pro
import turtle_trading

FEE_RATE = 0.0002
SLIPPAGE_RATE = 0.0005
STARTING_BALANCE = 25.0
ORDER_NOTIONAL = 5.0
MIN_NOTIONAL = 1.0


def fetch_minutes(days):
    exchange = ccxt.binanceus({"enableRateLimit": True})
    markets = exchange.load_markets()
    market = markets.get("BTC/USD")
    if not market or not market.get("active", True):
        raise RuntimeError("BTC/USD is not available/active on Binance.US.")
    limits = market.get("limits") or {}
    min_cost = ((limits.get("cost") or {}).get("min")) or MIN_NOTIONAL
    since = exchange.milliseconds() - days * 86_400_000
    cursor = since
    rows = []
    while cursor < exchange.milliseconds() - 60_000:
        batch = exchange.fetch_ohlcv("BTC/USD", timeframe="1m", since=cursor, limit=1000)
        if not batch:
            break
        rows.extend(batch)
        next_cursor = int(batch[-1][0]) + 60_000
        if next_cursor <= cursor:
            raise RuntimeError("Binance.US candle pagination did not advance.")
        cursor = next_cursor
        if len(batch) < 1000:
            break
        time.sleep(exchange.rateLimit / 1000)
    by_time = {int(row[0]): row for row in rows}
    now_ms = exchange.milliseconds()
    rows = [by_time[t] for t in sorted(by_time) if t + 60_000 <= now_ms]
    if len(rows) < int(days * 1440 * 0.95):
        raise RuntimeError(f"Insufficient 1m history: received {len(rows)} candles for {days} days.")
    gaps = sum(1 for a, b in zip(rows, rows[1:]) if int(b[0]) - int(a[0]) > 60_000)
    return exchange, rows, float(min_cost), gaps


def aggregate_daily(minutes, now_ms):
    groups = {}
    for row in minutes:
        day = int(row[0]) // 86_400_000
        groups.setdefault(day, []).append(row)
    current_day = now_ms // 86_400_000
    result = []
    for day in sorted(groups):
        chunk = groups[day]
        if day == current_day or int(chunk[0][0]) > day * 86_400_000 + 60_000:
            continue
        if int(chunk[-1][0]) + 60_000 < (day + 1) * 86_400_000:
            continue
        result.append([
            day * 86_400_000, float(chunk[0][1]),
            max(float(x[2]) for x in chunk), min(float(x[3]) for x in chunk),
            float(chunk[-1][4]), sum(float(x[5]) for x in chunk),
        ])
    return result


def close_position(position, raw_price, fee_rate, slippage_rate, reason):
    exit_price = float(raw_price) * (1.0 - slippage_rate)
    gross = position["qty"] * exit_price
    exit_fee = gross * fee_rate
    net_pnl = gross - exit_fee - position["entry_total_cost"]
    return {
        "entry_time": position["entry_time"], "exit_time": None,
        "entry_price": position["entry_price"], "exit_price": exit_price,
        "qty": position["qty"], "entry_fee": position["entry_fee"],
        "exit_fee": exit_fee, "net_pnl": net_pnl,
        "return_on_notional_pct": net_pnl / position["notional"] * 100.0,
        "exit_reason": reason,
    }


def simulate(name, bars, signal_fn, start_ts, min_cost):
    balance = STARTING_BALANCE
    position = None
    pending = None
    trades = []
    equity_curve = [balance]
    skipped_minimum = 0
    for i, candle in enumerate(bars):
        ts, open_, high, low, close = int(candle[0]), *map(float, candle[1:5])
        if pending and ts >= start_ts:
            action, pending = pending, None
            if action["side"] == "BUY" and position is None:
                if ORDER_NOTIONAL < min_cost or balance < ORDER_NOTIONAL * (1 + FEE_RATE):
                    skipped_minimum += 1
                else:
                    entry_price = open_ * (1 + SLIPPAGE_RATE)
                    qty = ORDER_NOTIONAL / entry_price
                    entry_fee = ORDER_NOTIONAL * FEE_RATE
                    position = {
                        "qty": qty, "notional": ORDER_NOTIONAL, "entry_price": entry_price,
                        "entry_fee": entry_fee, "entry_total_cost": qty * entry_price + entry_fee,
                        "entry_time": datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat(),
                        "stop": entry_price - action["stop_distance"] if action.get("stop_distance") else None,
                    }
            elif action["side"] == "SELL" and position is not None:
                trade = close_position(position, open_, FEE_RATE, SLIPPAGE_RATE, "signal")
                trade["exit_time"] = datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat()
                trades.append(trade)
                balance += trade["net_pnl"]
                equity_curve.append(balance)
                position = None

        if position is not None and position.get("stop") is not None and low <= position["stop"]:
            trade = close_position(position, min(open_, position["stop"]), FEE_RATE, SLIPPAGE_RATE, "2xATR_stop")
            trade["exit_time"] = datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat()
            trades.append(trade)
            balance += trade["net_pnl"]
            equity_curve.append(balance)
            position, pending = None, None

        if ts < start_ts:
            continue
        result = signal_fn(i, bars)
        signal = result.get("signal", "WAIT")
        if position is None and pending is None and signal == "BUY":
            distance = result.get("stop_distance")
            if not distance and result.get("atr"):
                distance = 2.0 * float(result["atr"])
            pending = {"side": "BUY", "stop_distance": float(distance) if distance else None}
        elif position is not None and pending is None and signal == "SELL":
            pending = {"side": "SELL"}

    if position is not None and bars:
        last = bars[-1]
        trade = close_position(position, float(last[4]), FEE_RATE, SLIPPAGE_RATE, "end_of_test")
        trade["exit_time"] = datetime.fromtimestamp(int(last[0]) / 1000, timezone.utc).isoformat()
        trades.append(trade)
        balance += trade["net_pnl"]
        equity_curve.append(balance)

    wins = sum(t["net_pnl"] > 0 for t in trades)
    gross_profit = sum(t["net_pnl"] for t in trades if t["net_pnl"] > 0)
    gross_loss = -sum(t["net_pnl"] for t in trades if t["net_pnl"] < 0)
    peak, max_drawdown = STARTING_BALANCE, 0.0
    for equity in equity_curve:
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak * 100.0)
    return {
        "strategy": name, "trades": len(trades), "wins": wins,
        "win_rate_pct": wins / len(trades) * 100.0 if trades else 0.0,
        "net_pnl_usd": round(balance - STARTING_BALANCE, 6),
        "ending_balance_usd": round(balance, 6),
        "return_pct": round((balance / STARTING_BALANCE - 1) * 100.0, 4),
        "max_drawdown_pct": round(max_drawdown, 4),
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (None if not gross_profit else "inf"),
        "average_net_trade_usd": round(sum(t["net_pnl"] for t in trades) / len(trades), 6) if trades else 0.0,
        "skipped_minimum_notional": skipped_minimum, "trades_detail": trades,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--output", default="backtest_report.json")
    args = parser.parse_args()
    if args.days < 35 or args.days > 180:
        raise SystemExit("--days must be between 35 and 180.")
    exchange, minutes, min_cost, gaps = fetch_minutes(args.days)
    now_ms = exchange.milliseconds()
    daily = aggregate_daily(minutes, now_ms)
    if len(daily) < 30:
        raise RuntimeError(f"Only {len(daily)} complete daily candles available; need at least 30.")
    trade_start_ts = daily[20][0]

    def base_signal(i, rows):
        window = rows[max(0, i - 219):i + 1]
        day_start = (int(rows[i][0]) // 86_400_000) * 86_400_000
        session = [r for r in rows[max(0, i - 1439):i + 1] if int(r[0]) >= day_start]
        return btc_1m_pro._evaluate_base(window, session_candles=session)

    def bnf_signal(i, rows):
        return bnf_elastic.evaluate(rows[max(0, i - 20):i + 1])

    def turtle_signal(i, rows):
        return turtle_trading.evaluate(rows[max(0, i - 20):i + 1])

    results = [
        simulate("BTC 1M Pro", minutes, base_signal, trade_start_ts, min_cost),
        simulate("BNF Elastic 3σ", minutes, bnf_signal, trade_start_ts, min_cost),
        simulate("Turtle 20/10 daily", daily, turtle_signal, trade_start_ts, min_cost),
    ]
    report = {
        "exchange": "Binance.US", "symbol": "BTC/USD",
        "data_start_utc": datetime.fromtimestamp(minutes[0][0] / 1000, timezone.utc).isoformat(),
        "data_end_utc": datetime.fromtimestamp(minutes[-1][0] / 1000, timezone.utc).isoformat(),
        "minute_candles": len(minutes), "complete_daily_candles": len(daily),
        "minute_gaps_over_1m": gaps,
        "common_trade_start_utc": datetime.fromtimestamp(trade_start_ts / 1000, timezone.utc).isoformat(),
        "fee_model": {"taker_fee_each_side": FEE_RATE, "slippage_each_side_assumption": SLIPPAGE_RATE},
        "sizing": {"starting_balance_usd": STARTING_BALANCE, "fixed_order_notional_usd": ORDER_NOTIONAL,
                   "minimum_market_cost_usd": min_cost},
        "results": results,
        "important_limitations": [
            "Public historical OHLCV only; no private account fee tier was read.",
            "Taker fee uses the published standard Binance.US rate for non-Tier-0 spot pairs.",
            "Slippage is a fixed 5 bps per side assumption, not measured historical order-book slippage.",
            "BTC 1M Pro is evaluated on a rolling 220-candle window; VWAP uses the available UTC-day window.",
            "Turtle uses completed UTC daily candles; BTC 1M Pro and BNF Elastic use completed 1m candles.",
            "Fixed USD 5 notional, one position at a time, long-only spot, no compounding or partial fills.",
            "Signals execute at the next candle open; stops use intrabar lows with gap-aware fills.",
            "This is a preliminary model, not a guarantee of live execution or future profitability.",
        ],
    }
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
    for item in results:
        print(
            f'{item["strategy"]}: trades={item["trades"]}, win_rate={item["win_rate_pct"]:.2f}%, '
            f'net={item["net_pnl_usd"]:.4f} USD, return={item["return_pct"]:.2f}%, '
            f'max_DD={item["max_drawdown_pct"]:.2f}%, PF={item["profit_factor"]}'
        )
    print(f"Report written to {args.output}")


if __name__ == "__main__":
    main()
