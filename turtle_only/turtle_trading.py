"""Independent, long-only Turtle engine for Binance.US BTC/USD Spot.

The engine never imports or calls the legacy indicator/execution stack. It uses
completed DAILY bars for Donchian channels and Wilder's original 20-day N.
Intraday ticker prices trigger entries, exits, protective stops and add-ons.
This is a single-market Spot adaptation: short positions and portfolio
diversification across futures markets are intentionally unsupported.
"""
from copy import deepcopy
from math import isfinite


def _validate(rows):
    normalized = []
    for row in rows or []:
        if len(row) < 6:
            raise ValueError("Turtle requires OHLCV rows with six fields.")
        ts, o, h, low, close, volume = row[:6]
        vals = [float(o), float(h), float(low), float(close), float(volume or 0)]
        if not all(isfinite(v) for v in vals):
            raise ValueError("Turtle received non-finite OHLCV values.")
        o, h, low, close, volume = vals
        if min(o, h, low, close) <= 0 or h < max(o, close, low) or low > min(o, close) or volume < 0:
            raise ValueError("Turtle received invalid OHLCV values.")
        normalized.append((int(ts), o, h, low, close, volume))
    normalized.sort(key=lambda x: x[0])
    if len({r[0] for r in normalized}) != len(normalized):
        raise ValueError("Turtle candles contain duplicate timestamps.")
    return normalized


def calculate_n(daily_candles, period=20):
    """Original Turtle N: 20-day Wilder-smoothed True Range."""
    rows = _validate(daily_candles)
    if period < 2:
        raise ValueError("N period must be >= 2.")
    if len(rows) < period + 1:
        return None
    true_ranges = []
    for i in range(1, len(rows)):
        _, _, high, low, _, _ = rows[i]
        previous_close = rows[i - 1][4]
        true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    value = sum(true_ranges[:period]) / period
    for tr in true_ranges[period:]:
        value = ((period - 1) * value + tr) / period
    return value


def evaluate(closed_candles, entry_period=20, exit_period=10, atr_period=20, stop_atr=2.0):
    """Compatibility signal helper; completed-candle only, no position state."""
    rows = _validate(closed_candles)
    if entry_period < 2 or exit_period < 2 or atr_period < 2 or stop_atr <= 0:
        raise ValueError("Turtle periods must be >= 2 and stop_atr must be positive.")
    needed = max(entry_period, exit_period, atr_period) + 1
    if len(rows) < needed:
        return {"signal": "WAIT", "ready": False, "confirmed": True,
                "reason": f"Turtle: needs {needed} completed candles; received {len(rows)}."}
    entry_high = max(r[2] for r in rows[-entry_period-1:-1])
    exit_low = min(r[3] for r in rows[-exit_period-1:-1])
    n_value = calculate_n(rows, atr_period)
    close = rows[-1][4]
    signal = "BUY" if close > entry_high else "SELL" if close < exit_low else "WAIT"
    return {"signal": signal, "ready": True, "confirmed": True, "entry_period": entry_period,
            "exit_period": exit_period, "atr_period": atr_period, "stop_atr": stop_atr,
            "atr": n_value, "prior_entry_high": entry_high, "prior_exit_low": exit_low,
            "close": close, "stop_distance": stop_atr * n_value,
            "reason": f"Turtle {signal}: completed daily candle evaluation.",
            "candle_time": int(rows[-1][0] / 1000)}


def _channel(rows, lookback, field):
    return (max(r[field] for r in rows[-lookback-1:-1]) if field == 2
            else min(r[field] for r in rows[-lookback-1:-1]))


def initial_state(starting_cash=25.0):
    return {
        "version": 2, "cash_usd": float(starting_cash), "position": None,
        "last_daily_candle": 0,
        # System 1's skip rule is evaluated against the outcome of the prior
        # 20-day breakout, including a breakout that was skipped.
        "last_s1_breakout_profitable": False,
        "s1_skip_tracker": None, "s1_breakout_armed": True, "s2_breakout_armed": True,
        "realized_pnl_usd": 0.0, "fees_paid_usd": 0.0,
        "trades": [], "events": []
    }


def _fee(notional, fee_rate):
    return max(0.0, notional) * max(0.0, fee_rate)


def on_price(daily_candles, state, price, equity_usd, *,
             max_order_usd=5.0, max_exposure_usd=25.0,
             risk_fraction=0.01, fee_rate=0.001,
             min_notional_usd=1.0, max_units=4,
             tick_size=0.01, bar_open=None):
    """Advance one long-only BTC/USD Turtle position using completed daily bars.

    S1's skip tracker simulates every skipped 20-day breakout until its 2N
    stop or 10-day channel exit, so skipped breakouts count in the next rule.
    S2 remains an independent 55-day system. This Spot adaptation cannot short.
    """
    rows = _validate(daily_candles)
    result_state = deepcopy(state or initial_state())
    if "last_s1_breakout_profitable" not in result_state:
        result_state["last_s1_breakout_profitable"] = bool(result_state.get("last_s1_trade_profitable", False))
    result_state.setdefault("s1_skip_tracker", None)
    result_state.setdefault("s1_breakout_armed", True)
    result_state.setdefault("s2_breakout_armed", True)
    intents = []
    if len(rows) < 56:
        return result_state, [{"action": "WAIT", "reason": "Need 56 completed daily candles."}]
    n_value = calculate_n(rows, 20)
    price = float(price or 0)
    equity_usd = max(0.0, float(equity_usd or 0))
    tick_size = max(0.0, float(tick_size or 0))
    if not n_value or n_value <= 0 or price <= 0:
        return result_state, [{"action": "WAIT", "reason": "N or ticker price unavailable."}]

    high20, low10 = _channel(rows, 20, 2), _channel(rows, 10, 3)
    high55, low20 = _channel(rows, 55, 2), _channel(rows, 20, 3)
    max_order_usd = min(5.0, max(0.0, float(max_order_usd)))
    max_exposure_usd = min(25.0, max(0.0, float(max_exposure_usd)))
    cash = max(0.0, float(result_state.get("cash_usd", 0.0)))
    tracker = result_state.get("s1_skip_tracker")

    # Resolve the outcome of a skipped S1 breakout before considering a new one.
    if tracker:
        hypothetical_stop = float(tracker["stop_price"])
        if price <= hypothetical_stop:
            result_state["last_s1_breakout_profitable"] = False
            result_state["s1_skip_tracker"] = None
            intents.append({"action": "S1_SKIPPED_BREAKOUT_LOSS",
                            "entry_price": tracker["entry_price"], "exit_price": price,
                            "reason": "Hypothetical 2N stop reached; next S1 breakout is eligible."})
        elif price <= low10:
            hypothetical_pnl = (price - float(tracker["entry_price"])) / float(tracker["entry_price"])
            profitable = hypothetical_pnl > (2.0 * max(0.0, fee_rate))
            result_state["last_s1_breakout_profitable"] = profitable
            result_state["s1_skip_tracker"] = None
            intents.append({"action": "S1_SKIPPED_BREAKOUT_RESOLVED",
                            "entry_price": tracker["entry_price"], "exit_price": price,
                            "profitable": profitable,
                            "reason": "Hypothetical 10-day channel exit resolved the skipped S1 breakout."})

    position = result_state.get("position")
    if position:
        stop = float(position["stop_price"])
        system = position["system"]
        exit_channel = low10 if system == "S1" else low20
        if price <= stop or price <= exit_channel:
            qty = float(position["qty"])
            notional = qty * price
            fee = _fee(notional, fee_rate)
            proceeds = max(0.0, notional - fee)
            cost = float(position["cost_usd"])
            entry_fees = float(position.get("entry_fees_usd", 0.0))
            pnl = proceeds - cost - entry_fees
            result_state["cash_usd"] = cash + proceeds
            result_state["realized_pnl_usd"] = float(result_state.get("realized_pnl_usd", 0.0)) + pnl
            result_state["fees_paid_usd"] = float(result_state.get("fees_paid_usd", 0.0)) + fee
            if system == "S1":
                result_state["last_s1_breakout_profitable"] = pnl > 0
            trade = {"system": system, "entry_price": position["average_entry"],
                     "exit_price": price, "qty": qty, "net_pnl_usd": pnl,
                     "exit_reason": "2N_STOP" if price <= stop else "CHANNEL_EXIT"}
            result_state.setdefault("trades", []).append(trade)
            result_state["trades"] = result_state["trades"][-200:]
            result_state["position"] = None
            intents.append({"action": "SELL", **trade, "fee_usd": fee})
            return result_state, intents

        units = int(position.get("units", 1))
        next_add = float(position["last_add_price"]) + 0.5 * n_value
        if units < max_units and price >= next_add:
            exposure = float(position["qty"]) * price
            remaining_exposure = max(0.0, max_exposure_usd - exposure)
            unit_qty = equity_usd * max(0.0, risk_fraction) / n_value
            spend = min(unit_qty * price, max_order_usd, remaining_exposure,
                        cash / (1 + max(0.0, fee_rate)))
            if spend >= min_notional_usd:
                qty = spend / price
                fee = _fee(spend, fee_rate)
                result_state["cash_usd"] = cash - spend - fee
                position["qty"] = float(position["qty"]) + qty
                position["cost_usd"] = float(position["cost_usd"]) + spend
                position["entry_fees_usd"] = float(position.get("entry_fees_usd", 0.0)) + fee
                position["units"] = units + 1
                position["last_add_price"] = price
                # Original Turtle stop for the whole campaign moves to 2N
                # below the latest unit's actual entry/add price.
                position["stop_price"] = max(float(position["stop_price"]), price - 2.0 * n_value)
                position["average_entry"] = position["cost_usd"] / max(position["qty"], 1e-12)
                result_state["fees_paid_usd"] = float(result_state.get("fees_paid_usd", 0.0)) + fee
                intents.append({"action": "BUY_ADD", "system": system, "price": price,
                                "qty": qty, "notional_usd": spend, "fee_usd": fee,
                                "units": units + 1, "stop_price": position["stop_price"]})
            return result_state, intents
        return result_state, intents or [{"action": "HOLD", "system": system,
                                           "stop_price": stop, "units": units, "n": n_value}]

    # System 2 always takes its own 55-day breakout, regardless of S1 skip state.
    # System 1 takes 20-day breakouts only when the previous S1 breakout was not
    # profitable. A skipped breakout is tracked hypothetically through exit/stop.
    threshold20 = high20 + tick_size
    threshold55 = high55 + tick_size
    open_price = float(bar_open) if bar_open is not None else None

    s2_above = price >= threshold55 or (open_price is not None and open_price >= threshold55)
    s1_above = price >= threshold20 or (open_price is not None and open_price >= threshold20)
    if not s1_above:
        result_state["s1_breakout_armed"] = True
    if not s2_above:
        result_state["s2_breakout_armed"] = True
    s2_triggered = s2_above and bool(result_state.get("s2_breakout_armed", True))
    s1_triggered = s1_above and bool(result_state.get("s1_breakout_armed", True))
    entry_price_20 = open_price if open_price is not None and open_price >= threshold20 else price
    entry_price_55 = open_price if open_price is not None and open_price >= threshold55 else price

    chosen = None
    if s2_triggered:
        result_state["s2_breakout_armed"] = False
        chosen = ("S2", entry_price_55, "SYSTEM_2_55_DAY_BREAKOUT", low20)
    elif s1_triggered:
        result_state["s1_breakout_armed"] = False
        if result_state.get("last_s1_breakout_profitable") and not result_state.get("s1_skip_tracker"):
            result_state["s1_skip_tracker"] = {
                "entry_price": entry_price_20,
                "stop_price": entry_price_20 - 2.0 * n_value,
                "entry_time": int(rows[-1][0])
            }
            intents.append({"action": "SKIP_S1", "entry_price": entry_price_20,
                            "stop_price": entry_price_20 - 2.0 * n_value,
                            "reason": "Previous S1 breakout was profitable; track this skipped breakout until its hypothetical exit."})
        elif not result_state.get("s1_skip_tracker"):
            chosen = ("S1", entry_price_20, "SYSTEM_1_20_DAY_BREAKOUT", low10)

    if not chosen:
        return result_state, intents or [{"action": "WAIT", "reason": "No eligible Turtle entry breakout.",
                                          "n": n_value, "s1_entry": threshold20,
                                          "s2_entry": threshold55}]

    system, entry_price, reason, _exit_channel = chosen
    unit_qty = equity_usd * max(0.0, risk_fraction) / n_value
    exposure = 0.0
    spend = min(unit_qty * entry_price, max_order_usd, max_exposure_usd - exposure,
                cash / (1 + max(0.0, fee_rate)))
    if spend < min_notional_usd:
        return result_state, intents + [{"action": "BLOCKED_SIZE",
                "reason": "N-based 1% risk unit is below the exchange minimum or configured caps; risk is not increased.",
                "unit_notional": unit_qty * entry_price, "n": n_value}]
    qty = spend / entry_price
    fee = _fee(spend, fee_rate)
    result_state["cash_usd"] = cash - spend - fee
    result_state["fees_paid_usd"] = float(result_state.get("fees_paid_usd", 0.0)) + fee
    result_state["position"] = {
        "system": system, "units": 1, "qty": qty, "cost_usd": spend,
        "entry_fees_usd": fee, "average_entry": entry_price, "first_entry": entry_price,
        "last_add_price": entry_price, "n": n_value,
        "stop_price": entry_price - 2.0 * n_value,
        "entry_channel": 55 if system == "S2" else 20, "entry_reason": reason
    }
    intents.append({"action": "BUY", "system": system, "reason": reason,
                    "price": entry_price, "qty": qty, "notional_usd": spend,
                    "fee_usd": fee, "n": n_value,
                    "stop_price": entry_price - 2.0 * n_value, "units": 1})
    return result_state, intents
