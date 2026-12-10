"""Guarded live execution for Binance.US Spot BTC/USD.

Hard limits are enforced in this module, not just in configuration:
- no live trading order may exceed USD 5;
- aggregate BTC exposure may not exceed USD 25;
- sells are limited to bot-owned BTC inventory, USD 5 per trading order, and BTC/USD only.
Pending or ambiguous orders block subsequent orders pending manual reconciliation.
"""
import copy
import json
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

log = logging.getLogger("cryptobot.live")
STATE = Path(os.getenv("LIVE_STATE_PATH", "/data/live_state.json"))
HARD_MAX_ORDER_USD = 5.00
BOOTSTRAP_MAX_ORDER_USD = 5.00
BTC_FUNDING_MAX_ORDER_USD = 5.00
HARD_MAX_EXPOSURE_USD = 25.00
HARD_DAILY_LOSS_LIMIT_PCT = 0.02
MIN_ESTIMATED_EXIT_FEE_RATE = 0.001
SELL_FEE_SAFETY_MULTIPLIER = 1.25
SELL_SLIPPAGE_BUFFER_RATE = 0.002


def _amount_to_precision_ceil(exchange, symbol, amount, market):
    """Round a required BUY quantity up to the exchange's valid amount step.

    CCXT amount_to_precision normally truncates. That is safe for SELL sizing,
    but can turn a minimum-notional dust top-up into an order below the
    exchange minimum. This helper derives the step from CCXT market metadata
    and still validates the formatted result returned by the exchange adapter.
    """
    precision = (market.get("precision") or {}).get("amount")
    mode = getattr(exchange, "precisionMode", None)
    requested = Decimal(str(amount))
    if precision is None:
        return float(exchange.amount_to_precision(symbol, float(requested)))

    precision_value = Decimal(str(precision))
    if mode == 2:  # CCXT DECIMAL_PLACES
        step = Decimal(1).scaleb(-int(precision_value))
    elif mode == 4:  # CCXT TICK_SIZE
        step = precision_value
    elif mode == 3:  # CCXT SIGNIFICANT_DIGITS
        digits = int(precision_value)
        step = Decimal(1).scaleb(requested.adjusted() - digits + 1)
    elif precision_value >= 1 and precision_value == precision_value.to_integral_value():
        # Some exchange adapters expose an unset/nonstandard precisionMode.
        # An integer amount precision is still unambiguous decimal-place metadata
        # (e.g. 5 means a 0.00001 BTC step). Do not fall back to CCXT's truncator:
        # that can turn a $1.05 minimum-notional top-up into a $0.96 invalid order.
        step = Decimal(1).scaleb(-int(precision_value))
    elif precision_value > 0:
        # A fractional amount precision is a tick size when the mode is absent
        # or nonstandard (e.g. 0.00001 BTC).
        step = precision_value
    else:
        return float(exchange.amount_to_precision(symbol, float(requested)))

    if step <= 0:
        raise RuntimeError("Invalid Binance.US amount precision; refusing dust top-up.")

    rounded = (requested / step).to_integral_value(rounding=ROUND_CEILING) * step
    # Re-run CCXT formatting and make sure its truncation did not undo the
    # upward rounding. A small bounded loop handles adapters with odd formats.
    for _ in range(3):
        formatted = Decimal(str(exchange.amount_to_precision(symbol, float(rounded))))
        if formatted >= rounded:
            return float(formatted)
        rounded += step
    raise RuntimeError("Could not represent a rounded-up Binance.US amount safely.")


def _configured_cap(name, hard_cap):
    try:
        configured = float(os.getenv(name, str(hard_cap)))
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Invalid {name}; refusing live trading.") from exc
    if configured <= 0:
        raise RuntimeError(f"{name} must be positive; refusing live trading.")
    return min(configured, hard_cap)


def _read():
    try:
        data = json.loads(STATE.read_text())
        if data.get("pending_order"):
            raise RuntimeError("Unreconciled live order exists; refusing further orders.")
        data.setdefault("positions", {})
        return data
    except FileNotFoundError:
        return {"day": "", "day_start_equity": None, "positions": {}, "pending_order": None}
    except json.JSONDecodeError as exc:
        raise RuntimeError("Live state file is corrupt; refusing to trade.") from exc


def _save(data):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(STATE)


def _ensure_position_lots(position):
    """Migrate an aggregate position to one legacy lot, preserving its exact basis."""
    lots = position.get("lots")
    if isinstance(lots, list) and lots:
        return lots
    qty = max(0.0, float(position.get("qty") or 0))
    if qty <= 1e-12:
        position["lots"] = []
        return position["lots"]
    fee_known = bool(position.get("entry_fee_known")) and position.get("entry_fee_usd") is not None
    position["lots"] = [{
        "lot_id": str(position.get("order_id") or "legacy-aggregate"),
        "buy_order_id": position.get("order_id"),
        "time": position.get("last_buy_at"),
        "qty": qty,
        "cost_usd": max(0.0, float(position.get("cost") or 0)),
        "entry_fee_usd": float(position.get("entry_fee_usd") or 0) if fee_known else None,
        "fee_known": fee_known,
        "source": "legacy_position_migration",
    }]
    return position["lots"]


def _sync_position_from_lots(position):
    """Keep legacy aggregate fields consistent with the authoritative FIFO lots."""
    lots = _ensure_position_lots(position)
    lots = [lot for lot in lots if float(lot.get("qty") or 0) > 1e-12]
    position["lots"] = lots
    qty = sum(max(0.0, float(lot.get("qty") or 0)) for lot in lots)
    cost = sum(max(0.0, float(lot.get("cost_usd") or 0)) for lot in lots)
    fees_known = all(bool(lot.get("fee_known")) and lot.get("entry_fee_usd") is not None for lot in lots)
    position["qty"] = qty
    position["cost"] = cost
    position["entry_fee_known"] = fees_known
    position["entry_fee_usd"] = (
        sum(float(lot.get("entry_fee_usd") or 0) for lot in lots) if fees_known else None
    )
    position["entry_price"] = cost / qty if qty > 0 else 0.0
    return position


def _fifo_cost_allocation(position, disposed_qty, mutate=False):
    """Allocate BTC cost and buy fees to a sale using FIFO lots.

    disposed_qty includes BTC-denominated sell fees because those BTC also leave
    bot-owned inventory. USD proceeds and USD sell fees are accounted separately.
    """
    working = copy.deepcopy(position)
    lots = _ensure_position_lots(working)
    remaining_to_allocate = max(0.0, float(disposed_qty))
    allocated_cost = 0.0
    allocated_entry_fee = 0.0
    fees_known = True
    allocations = []
    for lot in lots:
        lot_qty = max(0.0, float(lot.get("qty") or 0))
        if lot_qty <= 1e-12 or remaining_to_allocate <= 1e-12:
            continue
        take = min(lot_qty, remaining_to_allocate)
        ratio = take / lot_qty
        lot_cost = max(0.0, float(lot.get("cost_usd") or 0)) * ratio
        lot_fee_known = bool(lot.get("fee_known")) and lot.get("entry_fee_usd") is not None
        lot_fee = float(lot.get("entry_fee_usd") or 0) * ratio if lot_fee_known else None
        allocated_cost += lot_cost
        if lot_fee_known:
            allocated_entry_fee += lot_fee
        else:
            fees_known = False
        allocations.append({
            "lot_id": lot.get("lot_id"),
            "buy_order_id": lot.get("buy_order_id"),
            "qty_disposed": take,
            "entry_cost_usd": lot_cost,
            "entry_fee_usd": lot_fee,
            "fee_known": lot_fee_known,
        })
        lot["qty"] = lot_qty - take
        lot["cost_usd"] = max(0.0, float(lot.get("cost_usd") or 0) - lot_cost)
        if lot_fee_known:
            lot["entry_fee_usd"] = max(0.0, float(lot.get("entry_fee_usd") or 0) - lot_fee)
        remaining_to_allocate -= take

    if remaining_to_allocate > 1e-9:
        raise RuntimeError(
            f"FIFO sale allocation exceeds tracked bot inventory by {remaining_to_allocate:.10f} BTC."
        )
    if mutate:
        position["lots"] = working["lots"]
        _sync_position_from_lots(position)
    return {
        "entry_cost_usd": allocated_cost,
        "entry_fee_usd": allocated_entry_fee if fees_known else None,
        "entry_fee_known": fees_known,
        "allocations": allocations,
    }


def _allocate_sale_proceeds_to_lots(fifo_result, gross_proceeds_usd, sell_fee_usd, sell_fee_known, sold_qty, disposed_qty):
    """Attribute gross proceeds to sold BTC and commissions to all disposed BTC."""
    allocations = copy.deepcopy(fifo_result["allocations"])
    total_disposed = max(float(disposed_qty), 1e-12)
    total_sold = max(float(sold_qty), 1e-12)
    remaining_sold = max(0.0, float(sold_qty))
    all_complete = bool(sell_fee_known) and bool(fifo_result["entry_fee_known"])
    total_net_profit = 0.0
    for lot in allocations:
        lot_qty = float(lot["qty_disposed"])
        sold_from_lot = min(lot_qty, remaining_sold)
        remaining_sold -= sold_from_lot
        gross_share = float(gross_proceeds_usd) * (sold_from_lot / total_sold)
        sell_fee_share = float(sell_fee_usd) * (lot_qty / total_disposed) if sell_fee_known else None
        entry_fee = lot.get("entry_fee_usd")
        complete = bool(lot.get("fee_known")) and entry_fee is not None and sell_fee_known
        net_profit = (
            gross_share - sell_fee_share - float(lot["entry_cost_usd"]) - float(entry_fee)
            if complete else None
        )
        lot["gross_proceeds_usd"] = gross_share
        lot["sell_fee_usd"] = sell_fee_share
        lot["net_profit_usd"] = net_profit
        if net_profit is None:
            all_complete = False
        else:
            total_net_profit += net_profit
    return allocations, total_net_profit if all_complete else None


def _append_buy_lot(position, *, net_qty, cost_usd, fee_usd, fee_known, order_id, created_at=None):
    """Append one confirmed BUY as a distinct cost-basis lot."""
    # An explicit empty list means this is a brand-new position; a missing
    # lots field means migrate the pre-existing aggregate into one legacy lot.
    if "lots" not in position:
        _ensure_position_lots(position)
    position.setdefault("lots", []).append({
        "lot_id": str(order_id),
        "buy_order_id": str(order_id),
        "time": created_at or datetime.now(timezone.utc).isoformat(),
        "qty": max(0.0, float(net_qty)),
        "cost_usd": max(0.0, float(cost_usd)),
        "entry_fee_usd": float(fee_usd) if fee_known else None,
        "fee_known": bool(fee_known),
        "source": "confirmed_buy",
    })
    _sync_position_from_lots(position)
    return position



def recover_known_auth_rejection():
    """Clear only the exact stale pending record from the logged -2015 rejection."""
    if os.getenv("RECOVER_REJECTED_PENDING_ORDER", "false").lower() != "true":
        return
    try:
        data = json.loads(STATE.read_text())
    except FileNotFoundError:
        log.info("Pending-order recovery requested; no live state file exists.")
        return
    except json.JSONDecodeError as exc:
        raise RuntimeError("Live state file is corrupt; refusing pending-order recovery.") from exc

    pending = data.get("pending_order")
    if not pending:
        log.info("Pending-order recovery requested; no pending order exists.")
        return
    created = str(pending.get("created_at") or "")
    known_rejected = (
        pending.get("symbol") == "BTC/USD"
        and pending.get("side") == "sell"
        and float(pending.get("max_usd") or 0) <= BOOTSTRAP_MAX_ORDER_USD
        and created.startswith(("2026-12-09T20:10:", "2026-12-09T20:13:49"))
    )
    if not known_rejected:
        raise RuntimeError(
            "Pending order does not match the exact Binance.US -2015 rejection; "
            "manual reconciliation is required."
        )
    data["pending_order"] = None
    _save(data)
    log.warning(
        "Cleared stale BTC/USD SELL pending record after confirmed Binance.US -2015 rejection; "
        "the exchange rejected the request and returned no order ID."
    )


def _balance(exchange):
    return exchange.fetch_balance()


def _btc_exposure_usd(state, price):
    """Count only BTC purchased and recorded by this bot, never manual holdings."""
    positions = state.get("positions") or {}
    return sum(max(0.0, float(p.get("qty") or 0)) for p in positions.values()) * price


def _equity_usd(exchange, balance, price):
    usd = float((balance.get("total") or {}).get("USD") or 0)
    btc = float((balance.get("total") or {}).get("BTC") or 0)
    return max(0.0, usd) + max(0.0, btc) * price



def ensure_bootstrap_funds(exchange):
    """One-time, explicitly authorized conversion of at most USD 5 of existing BTC.

    A durable pending intent is saved before submission. If execution becomes
    ambiguous, the pending record blocks retries until manual reconciliation.
    """
    state = _read()
    bootstrap = state.setdefault("bootstrap", {})
    if bootstrap.get("complete"):
        # Migrate the first authorized conversion from older state versions so its
        # exchange commission is included in lifetime fees when Binance exposes it.
        if "fee_known" not in bootstrap and bootstrap.get("order_id"):
            try:
                prior_order = exchange.fetch_order(bootstrap["order_id"], "BTC/USD")
                prior_price = float(prior_order.get("average") or exchange.fetch_ticker("BTC/USD").get("last") or 0)
                prior_fee, _, prior_known = _fee_details(exchange, prior_order, bootstrap["order_id"], "BTC/USD", prior_price)
                bootstrap["fee_known"] = prior_known
                if prior_known:
                    bootstrap["fee_usd"] = prior_fee
                    gross = float(bootstrap.get("gross_proceeds_usd") or bootstrap.get("proceeds_usd") or 0)
                    bootstrap["net_proceeds_usd"] = max(0.0, gross - prior_fee)
                    state["fees_paid_usd"] = float(state.get("fees_paid_usd") or 0) + prior_fee
                _save(state)
            except Exception as exc:
                log.warning("Could not reconcile commission for initial bootstrap order (%s).", type(exc).__name__)
        log.info("Initial BTC-to-USD bootstrap already completed; no existing BTC will be sold again.")
        return False

    symbol = "BTC/USD"
    balance = _balance(exchange)
    free_usd = float((balance.get("free") or {}).get("USD") or 0)
    market = exchange.market(symbol)
    limits = market.get("limits") or {}
    min_cost = float(((limits.get("cost") or {}).get("min")) or 1.0)
    if free_usd + 1e-8 >= min_cost:
        bootstrap.update({"complete": True, "reason": "sufficient_existing_usd",
                          "completed_at": datetime.now(timezone.utc).isoformat()})
        _save(state)
        log.info("Initial funding skipped: free USD already meets exchange minimum; no BTC sold.")
        return False

    ticker = exchange.fetch_ticker(symbol)
    price = float(ticker.get("last") or 0)
    free_btc = float((balance.get("free") or {}).get("BTC") or 0)
    if price <= 0 or free_btc <= 0:
        log.warning("Initial funding not possible: no valid BTC/USD price or free BTC; no order sent.")
        return False

    amount_limits = (limits.get("amount") or {})
    min_amount = float(amount_limits.get("min") or 0.00001)
    authorized_notional = min(BOOTSTRAP_MAX_ORDER_USD, free_btc * price)
    if authorized_notional + 1e-8 < min_cost:
        log.warning("Initial funding not possible: free BTC value %.2f is below exchange minimum %.2f; no order sent.",
                    authorized_notional, min_cost)
        return False

    raw_amount = min(free_btc, BOOTSTRAP_MAX_ORDER_USD / price)
    try:
        amount_text = exchange.amount_to_precision(symbol, raw_amount)
        amount = float(amount_text)
    except Exception as exc:
        log.warning("Initial funding blocked by BTC quantity precision (%s); no order sent.", type(exc).__name__)
        return False
    estimated_value = amount * price
    if (amount < min_amount or amount <= 0 or estimated_value + 1e-8 < min_cost
            or estimated_value > BOOTSTRAP_MAX_ORDER_USD + 1e-8):
        log.warning("Initial funding blocked by exchange quantity/minimum or USD 5 cap; no order sent.")
        return False

    state["pending_order"] = {
        "symbol": symbol, "side": "sell", "amount": amount,
        "max_usd": BOOTSTRAP_MAX_ORDER_USD, "purpose": "one_time_bootstrap",
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    _save(state)
    order, order_id, filled, proceeds, fee_usd, fee_btc, fee_known = _submit_and_confirm(exchange, symbol, "sell", amount, price)
    if proceeds > BOOTSTRAP_MAX_ORDER_USD + 1e-8:
        raise RuntimeError("Bootstrap SELL proceeds exceeded the USD 5 authorization; pending order retained.")
    bootstrap.update({
        "complete": True, "reason": "btc_converted_to_usd",
        "sold_btc": filled, "gross_proceeds_usd": proceeds,
        "fee_usd": fee_usd if fee_known else None,
        "net_proceeds_usd": max(0.0, proceeds - fee_usd) if fee_known else None,
        "fee_known": fee_known, "order_id": order_id,
        "completed_at": datetime.now(timezone.utc).isoformat()
    })
    if fee_known:
        state["fees_paid_usd"] = float(state.get("fees_paid_usd") or 0) + fee_usd
    state["pending_order"] = None
    _save(state)
    log.warning("One-time bootstrap SELL confirmed: BTC %.10f gross USD %.2f fee %s net USD %s; no further manual BTC will be sold.",
                filled, proceeds, f"{fee_usd:.4f}" if fee_known else "PENDING", f"{proceeds-fee_usd:.4f}" if fee_known else "PENDING")
    return True




def _reconcile_authorized_btc_funding_position(state):
    """Close any bot-tracked BTC inventory included in the user's authorized conversion."""
    funding = state.get("btc_funding") or {}
    if not funding.get("complete") or funding.get("position_reconciled"):
        return False

    positions = state.setdefault("positions", {})
    position = positions.get("BTC/USD")
    sold_btc = max(0.0, float(funding.get("sold_btc") or 0))
    orders = funding.get("orders") or []
    fees_complete = bool(orders) and all(
        order.get("fee_known") and order.get("fee_usd") is not None for order in orders
    )
    total_exit_fees = sum(float(order.get("fee_usd") or 0) for order in orders) if fees_complete else None
    total_proceeds = max(0.0, float(funding.get("gross_sold_usd") or 0))
    reconciliation = {"sold_btc": 0.0, "allocated_proceeds_usd": 0.0,
                      "allocated_exit_fees_usd": None, "net_realized_pnl_usd": None}

    if position and sold_btc > 0:
        position_qty = max(0.0, float(position.get("qty") or 0))
        if position_qty > 0:
            disposed_qty = min(position_qty, sold_btc)
            position_ratio = disposed_qty / position_qty
            sale_ratio = disposed_qty / sold_btc
            allocated_cost = float(position.get("cost") or 0) * position_ratio
            entry_fee_known = bool(position.get("entry_fee_known")) and position.get("entry_fee_usd") is not None
            allocated_entry_fee = float(position.get("entry_fee_usd") or 0) * position_ratio
            allocated_proceeds = total_proceeds * sale_ratio
            allocated_exit_fees = total_exit_fees * sale_ratio if fees_complete else None
            complete = fees_complete and entry_fee_known
            realized = (allocated_proceeds - allocated_exit_fees - allocated_cost - allocated_entry_fee) if complete else None

            remaining_qty = max(0.0, position_qty - disposed_qty)
            if remaining_qty <= 1e-12:
                positions.pop("BTC/USD", None)
            else:
                position["qty"] = remaining_qty
                position["cost"] = max(0.0, float(position.get("cost") or 0) - allocated_cost)
                if position.get("entry_fee_usd") is not None:
                    position["entry_fee_usd"] = max(0.0, float(position.get("entry_fee_usd") or 0) - allocated_entry_fee)
                position["entry_price"] = position["cost"] / remaining_qty if remaining_qty > 0 else 0.0

            if realized is not None:
                state["realized_pnl_usd"] = float(state.get("realized_pnl_usd") or 0) + realized
            trade = {
                "time": datetime.now(timezone.utc).isoformat(),
                "order_id": "authorized-btc-funding",
                "source": "user_authorized_btc_funding_reconciliation",
                "gross_proceeds_usd": allocated_proceeds,
                "sell_fee_usd": allocated_exit_fees,
                "entry_cost_usd": allocated_cost,
                "entry_fee_usd": allocated_entry_fee if entry_fee_known else None,
                "net_profit_usd": realized,
                "fee_complete": complete,
            }
            state.setdefault("closed_trades", []).append(trade)
            state["closed_trades"] = state["closed_trades"][-100:]
            reconciliation = {
                "sold_btc": disposed_qty,
                "allocated_proceeds_usd": allocated_proceeds,
                "allocated_exit_fees_usd": allocated_exit_fees,
                "net_realized_pnl_usd": realized,
            }

    funding["position_reconciled"] = True
    funding["position_reconciliation"] = reconciliation
    _save(state)
    log.info(
        "Authorized BTC funding position reconciliation complete: closed tracked BTC %.10f; "
        "allocated proceeds USD %.4f; realized PnL %s.",
        reconciliation["sold_btc"], reconciliation["allocated_proceeds_usd"],
        "PENDING FEE DATA" if reconciliation["net_realized_pnl_usd"] is None
        else f"{reconciliation['net_realized_pnl_usd']:.4f} USD"
    )
    return True

def ensure_authorized_btc_funding(exchange):
    """Convert the user's newly authorized BTC balance into BTC/USD quote funds once.

    Each market SELL is limited to USD 5 and the aggregate conversion is capped
    at USD 25. Ambiguous orders remain pending and stop all further execution.
    """
    try:
        configured_limit = float(os.getenv("BTC_FUNDING_LIMIT_USD", "0"))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Invalid BTC_FUNDING_LIMIT_USD; refusing BTC conversion.") from exc
    if configured_limit <= 0:
        log.info("Additional BTC funding is not enabled; no manual BTC will be sold.")
        return False

    authorized_limit = min(configured_limit, HARD_MAX_EXPOSURE_USD)
    symbol = "BTC/USD"
    state = _read()
    funding = state.setdefault("btc_funding", {})
    if funding.get("complete"):
        _reconcile_authorized_btc_funding_position(state)
        log.info("User-authorized BTC funding already completed; no further manual BTC will be sold.")
        return False

    saved_limit = float(funding.get("authorized_limit_usd") or authorized_limit)
    authorized_limit = min(authorized_limit, saved_limit, HARD_MAX_EXPOSURE_USD)
    funding.setdefault("authorized_limit_usd", authorized_limit)
    funding.setdefault("gross_sold_usd", 0.0)
    funding.setdefault("sold_btc", 0.0)
    funding.setdefault("fees_usd", 0.0)
    funding.setdefault("orders", [])
    _save(state)

    market = exchange.market(symbol)
    limits = market.get("limits") or {}
    min_cost = float(((limits.get("cost") or {}).get("min")) or 1.0)
    min_amount = float(((limits.get("amount") or {}).get("min")) or 0.00001)
    balance = _balance(exchange)
    remaining_btc = float((balance.get("free") or {}).get("BTC") or 0)
    sold_any = False
    attempts = 0

    while attempts < 25:
        attempts += 1
        remaining_budget = max(0.0, authorized_limit - float(funding.get("gross_sold_usd") or 0))
        ticker = exchange.fetch_ticker(symbol)
        price = float(ticker.get("last") or 0)
        if price <= 0:
            log.warning("Authorized BTC funding paused: invalid BTC/USD price; no order sent.")
            break

        balance = _balance(exchange)
        reported_btc = float((balance.get("free") or {}).get("BTC") or 0)
        remaining_btc = min(remaining_btc, reported_btc)
        available_value = remaining_btc * price
        if remaining_budget + 1e-8 < min_cost or available_value + 1e-8 < min_cost:
            break

        # Leave a small price-movement cushion so market execution stays below
        # both the per-order ceiling and the user's aggregate authorization.
        target_notional = min(BTC_FUNDING_MAX_ORDER_USD, remaining_budget, available_value) * 0.999
        raw_amount = min(remaining_btc, target_notional / price)
        try:
            amount_text = exchange.amount_to_precision(symbol, raw_amount)
            amount = float(amount_text)
        except Exception as exc:
            log.warning("Authorized BTC funding paused by quantity precision (%s).", type(exc).__name__)
            break
        estimated_notional = amount * price
        if (amount < min_amount or amount <= 0 or estimated_notional + 1e-8 < min_cost
                or estimated_notional > BTC_FUNDING_MAX_ORDER_USD + 1e-8
                or estimated_notional > remaining_budget + 1e-8):
            log.info("Authorized BTC funding complete or below exchange minimum; no further BTC order sent.")
            break

        state["pending_order"] = {
            "symbol": symbol, "side": "sell", "amount": amount,
            "max_usd": BTC_FUNDING_MAX_ORDER_USD, "purpose": "user_authorized_btc_funding",
            "created_at": datetime.now(timezone.utc).isoformat()
        }
        _save(state)
        order, order_id, filled, proceeds, fee_usd, fee_btc, fee_known = _submit_and_confirm(
            exchange, symbol, "sell", amount, price
        )
        if proceeds > BTC_FUNDING_MAX_ORDER_USD + 1e-8:
            raise RuntimeError("BTC funding SELL proceeds exceeded the USD 5 per-order hard cap; pending order retained.")
        if float(funding.get("gross_sold_usd") or 0) + proceeds > authorized_limit + 1e-8:
            raise RuntimeError("BTC funding exceeded the user's aggregate authorization; pending order retained.")

        funding["gross_sold_usd"] = float(funding.get("gross_sold_usd") or 0) + proceeds
        funding["sold_btc"] = float(funding.get("sold_btc") or 0) + filled
        if fee_known:
            funding["fees_usd"] = float(funding.get("fees_usd") or 0) + fee_usd
            state["fees_paid_usd"] = float(state.get("fees_paid_usd") or 0) + fee_usd
        funding.setdefault("orders", []).append({
            "order_id": order_id, "filled_btc": filled, "gross_proceeds_usd": proceeds,
            "fee_usd": fee_usd if fee_known else None, "fee_known": fee_known,
            "time": datetime.now(timezone.utc).isoformat()
        })
        funding["orders"] = funding["orders"][-25:]
        state["pending_order"] = None
        _save(state)
        remaining_btc = max(0.0, remaining_btc - filled - fee_btc)
        sold_any = True
        log.warning(
            "User-authorized BTC funding SELL confirmed: BTC %.10f gross USD %.4f fee %s "
            "aggregate gross USD %.4f/%.2f order_id=%s",
            filled, proceeds, f"{fee_usd:.4f} USD" if fee_known else "PENDING",
            float(funding["gross_sold_usd"]), authorized_limit, order_id
        )

    final_balance = _balance(exchange)
    final_price = float(exchange.fetch_ticker(symbol).get("last") or 0)
    final_btc = float((final_balance.get("free") or {}).get("BTC") or 0)
    remaining_budget = max(0.0, authorized_limit - float(funding.get("gross_sold_usd") or 0))
    if remaining_budget + 1e-8 < min_cost or final_btc * final_price + 1e-8 < min_cost:
        funding["complete"] = True
        funding["completed_at"] = datetime.now(timezone.utc).isoformat()
        funding["completion_reason"] = (
            "authorized_limit_reached" if remaining_budget + 1e-8 < min_cost
            else "remaining_btc_below_exchange_minimum"
        )
        _save(state)
        _reconcile_authorized_btc_funding_position(state)
        log.info(
            "User-authorized BTC funding finished: gross USD %.4f, BTC sold %.10f, "
            "fees USD %s; remaining free BTC %.10f is below the tradable minimum or authorization cap.",
            float(funding.get("gross_sold_usd") or 0), float(funding.get("sold_btc") or 0),
            f"{float(funding.get('fees_usd') or 0):.4f}" if funding.get("fees_usd") is not None else "PENDING",
            final_btc
        )
    else:
        funding["complete"] = False
        funding["last_attempt_at"] = datetime.now(timezone.utc).isoformat()
        _save(state)
        log.warning("Authorized BTC funding paused with tradable BTC remaining; it may resume on next worker start.")
    return sold_any

def validate_trade_permission(exchange):
    """Validate TRADE permission with a non-executing test BUY sized from free USD."""
    symbol = "BTC/USD"
    balance = _balance(exchange)
    free_usd = float((balance.get("free") or {}).get("USD") or 0)
    ticker = exchange.fetch_ticker(symbol)
    price = float(ticker.get("last") or 0)
    if price <= 0 or free_usd <= 0:
        log.warning("TRADE permission test skipped: no free USD or market price; worker will keep monitoring.")
        return False
    market = exchange.market(symbol)
    limits = market.get("limits") or {}
    min_cost = float(((limits.get("cost") or {}).get("min")) or 1.0)
    # Validate with a small BUY test sized from free USD. Binance's order/test
    # endpoint validates TRADE permission but never matches or executes the order.
    test_notional = min(5.00, free_usd)
    if test_notional + 1e-8 < min_cost:
        log.warning(
            "TRADE permission test skipped: available USD %.2f is below exchange minimum %.2f.",
            free_usd, min_cost
        )
        return False
    limit_price = float(exchange.price_to_precision(symbol, price))
    amount_text = exchange.amount_to_precision(symbol, test_notional / limit_price)
    amount = float(amount_text)
    if amount <= 0 or amount * limit_price + 1e-8 < min_cost:
        log.warning("TRADE permission test skipped: rounded BUY quantity is below exchange minimum.")
        return False
    try:
        market_id = market.get("id") or symbol.replace("/", "")
        exchange.request(
            "order/test",
            "private",
            "POST",
            {
                "symbol": market_id,
                "side": "BUY",
                "type": "LIMIT",
                "timeInForce": "GTC",
                # Keep CCXT's decimal string: float may stringify as scientific notation,
                # which Binance rejects for the quantity parameter.
                "quantity": amount_text,
                "price": limit_price,
            },
        )
    except Exception as exc:
        log.error("Binance.US TRADE permission test failed (no order was placed): %s", exc)
        raise RuntimeError(
            "Binance.US rejected the non-executing test order. No real order was submitted; "
            "check the API key's Spot Trading permission and the Railway egress IP allowlist."
        ) from exc
    log.info(
        "Binance.US TRADE permission test PASSED using /api/v3/order/test; "
        "test only, no order was executed. qty=%.10f price=%.2f",
        amount, limit_price
    )
    return True


def validate_private_connection(exchange):
    balance = _balance(exchange)
    usd = float((balance.get("free") or {}).get("USD") or 0)
    btc = float((balance.get("free") or {}).get("BTC") or 0)
    log.info("Binance.US private API authenticated; free USD=%.2f, free BTC=%.8f. No order was placed.", usd, btc)
    return usd


def _fee_details(exchange, order, order_id, symbol, price):
    """Return actual commission converted to USD, BTC commission, and completeness."""
    records = order.get("fees") or []
    if not records and order.get("fee"):
        records = [order.get("fee")]
    if not records:
        info = order.get("info") or {}
        fills = info.get("fills") or []
        if fills:
            records = [
                {"cost": fill.get("commission"), "currency": fill.get("commissionAsset")}
                for fill in fills if fill.get("commission") is not None
            ]
    if not records and order_id and hasattr(exchange, "fetch_my_trades"):
        try:
            trades = exchange.fetch_my_trades(symbol, None, 100, {"orderId": order_id})
            for trade in trades or []:
                records.extend(trade.get("fees") or ([trade["fee"]] if trade.get("fee") else []))
                info = trade.get("info") or {}
                if not trade.get("fee") and info.get("commission") is not None:
                    records.append({"cost": info.get("commission"), "currency": info.get("commissionAsset")})
        except Exception as exc:
            log.warning("Could not retrieve exact commission from Binance.US trades (%s).", type(exc).__name__)

    fee_usd = 0.0
    fee_btc = 0.0
    known = bool(records)
    for item in records:
        try:
            amount = float(item.get("cost") if item.get("cost") is not None else item.get("amount") or 0)
            currency = str(item.get("currency") or "").upper()
        except (TypeError, ValueError):
            known = False
            continue
        if amount <= 0:
            continue
        if currency in ("USD", "USDT", "USDC"):
            fee_usd += amount
        elif currency == "BTC":
            fee_btc += amount
            fee_usd += amount * price
        elif currency:
            pair = currency + "/USD"
            try:
                if pair in getattr(exchange, "markets", {}):
                    fee_usd += amount * float(exchange.fetch_ticker(pair).get("last") or 0)
                else:
                    known = False
            except Exception:
                known = False
        else:
            known = False
    return fee_usd, fee_btc, known


def _submit_and_confirm(exchange, symbol, side, amount, price):
    try:
        order = exchange.create_order(symbol, "market", side, amount)
    except Exception as exc:
        # Binance.US -2015 is an explicit HTTP 401 rejection before order acceptance.
        # Clear only the exact matching pending intent; preserve all ambiguous failures.
        message = str(exc)
        if "-2015" in message and "Invalid API-key, IP, or permissions for action" in message:
            try:
                data = json.loads(STATE.read_text())
                pending = data.get("pending_order") or {}
                same_order = (
                    pending.get("symbol") == symbol
                    and pending.get("side") == side
                    and abs(float(pending.get("amount") or 0) - float(amount)) <= 1e-12
                )
                if same_order:
                    data["pending_order"] = None
                    _save(data)
                    log.error("Cleared pending %s %s intent after explicit Binance.US -2015 HTTP 401; exchange returned no order ID.", side.upper(), symbol)
            except Exception:
                log.exception("Could not safely clear pending intent after Binance.US -2015; manual reconciliation remains required.")
        raise
    order_id = order.get("id")
    if order_id:
        order = exchange.fetch_order(order_id, symbol)
    filled = float(order.get("filled") or 0)
    cost = float(order.get("cost") or (filled * float(order.get("average") or price)))
    if order.get("status") != "closed" or filled <= 0 or filled + 1e-12 < amount:
        raise RuntimeError(
            f"{side.title()} order is not fully closed; pending order retained for manual reconciliation."
        )
    fee_usd, fee_btc, fee_known = _fee_details(exchange, order, order_id, symbol, float(order.get("average") or price))
    return order, order_id, filled, cost, fee_usd, fee_btc, fee_known


def process_signal(exchange, symbol, signal, reference_price, atr=None):
    if os.getenv("LIVE_TRADING", "false").lower() != "true":
        raise RuntimeError("Live execution called while LIVE_TRADING is not true.")
    if symbol != "BTC/USD":
        log.warning("LIVE BLOCK: only BTC/USD is authorized; received %s", symbol)
        return

    max_order = _configured_cap("MAX_POSITION_USD", HARD_MAX_ORDER_USD)
    max_exposure = _configured_cap("MAX_TOTAL_EXPOSURE_USD", HARD_MAX_EXPOSURE_USD)
    state = _read()
    balance = _balance(exchange)
    market = exchange.market(symbol)
    ticker = exchange.fetch_ticker(symbol)
    price = float(ticker.get("last") or reference_price or 0)
    if price <= 0:
        raise RuntimeError("Invalid BTC/USD market price; refusing order.")

    today = datetime.now(timezone.utc).date().isoformat()
    equity = _equity_usd(exchange, balance, price)
    if state.get("day") != today:
        state["day"] = today
        state["day_start_equity"] = equity
        _save(state)
    baseline = float(state.get("day_start_equity") or equity)
    if baseline <= 0:
        raise RuntimeError("Could not establish positive daily equity baseline.")
    daily_pnl = equity - baseline
    # Use the persisted start-of-day equity as a stable denominator. This
    # prevents the loss threshold from shrinking as equity falls intraday.
    daily_loss_limit = baseline * HARD_DAILY_LOSS_LIMIT_PCT
    loss_stop = daily_pnl <= -daily_loss_limit
    exposure = _btc_exposure_usd(state, price)
    log.info(
        "LIVE risk check BTC/USD equity=%.2f BTC_exposure=%.2f daily_pnl=%.2f "
        "order_cap=%.2f exposure_cap=%.2f daily_stop=%.2f",
        equity, exposure, daily_pnl, max_order, max_exposure, daily_loss_limit
    )

    position = state["positions"].get(symbol)
    force_exit = False
    # Volatility-adjusted protective exit: initial 2 ATR stop, then a 2.5 ATR
    # trailing stop from the highest observed price. Stops never move down.
    if position and not position.get("dust_only"):
        try:
            atr_value = float(atr or 0)
        except (TypeError, ValueError):
            atr_value = 0.0
        if atr_value > 0:
            entry_price = float(position.get("entry_price") or price)
            peak_price = max(float(position.get("peak_price") or entry_price), price)
            prior_stop = float(position.get("stop_price") or (entry_price - 2.0 * atr_value))
            trailing_stop = peak_price - 2.5 * atr_value
            stop_price = max(prior_stop, trailing_stop)
            position["peak_price"] = peak_price
            position["stop_price"] = stop_price
            position["last_atr"] = atr_value
            _save(state)
            if price <= stop_price:
                force_exit = True
                signal = "SELL"
                log.warning(
                    "ATR PROTECTIVE EXIT BTC/USD: price=%.2f stop=%.2f peak=%.2f atr=%.2f; "
                    "loss-making exits are permitted by this protective stop.",
                    price, stop_price, peak_price, atr_value
                )
    limits = market.get("limits") or {}
    min_cost = float(((limits.get("cost") or {}).get("min")) or 1.0)

    # Monitor the net-profit take-profit on every worker scan, independently
    # of the strategy signal. The SELL branch below performs the exact fee and
    # slippage-adjusted check before submitting any market order.
    if position and not position.get("dust_only") and not force_exit and signal == "WAIT":
        entry_price = float(position.get("entry_price") or 0)
        if entry_price > 0 and price > entry_price:
            log.info(
                "LIVE TAKE-PROFIT MONITOR BTC/USD: price %.2f is above entry %.2f; "
                "checking the 2%% net target independently of signal %s.",
                price, entry_price, signal
            )
            signal = "SELL"

    if signal == "BUY":
        if loss_stop:
            log.warning("LIVE BLOCK BUY: daily loss circuit breaker reached.")
            return
        if position:
            # Permit controlled scale-ins on fresh BUY signals, but never more
            # often than once per minute. Exposure and available-cash caps below
            # remain authoritative; a position alone is not a reason to ignore
            # every later valid entry signal.
            last_buy_text = position.get("last_buy_at")
            if last_buy_text:
                try:
                    last_buy = datetime.fromisoformat(str(last_buy_text).replace("Z", "+00:00"))
                    elapsed = (datetime.now(timezone.utc) - last_buy).total_seconds()
                    if elapsed < 60:
                        log.info("LIVE HOLD: scale-in cooldown %.1fs remaining.", max(0.0, 60.0 - elapsed))
                        return
                except (TypeError, ValueError):
                    log.warning("LIVE HOLD: invalid last_buy_at state; refusing scale-in until reconciled.")
                    return
            entry_price_guard = float(position.get("entry_price") or 0)
            if entry_price_guard <= 0:
                log.warning("LIVE BLOCK BUY: bot position average entry is unknown; refusing an unverified scale-in.")
                return
            if price >= entry_price_guard:
                log.info(
                    "LIVE BLOCK BUY: refusing to average up; current price %.2f is not below "
                    "bot position average entry %.2f.",
                    price, entry_price_guard
                )
                return
            log.info("LIVE BUY: discounted scale-in below average entry; checking cash and exposure caps.")
        free_usd = float((balance.get("free") or {}).get("USD") or 0)
        remaining_exposure = max(0.0, max_exposure - exposure)
        spend = min(max_order, free_usd, remaining_exposure)
        if spend + 1e-9 < min_cost:
            log.info(
                "LIVE BLOCK BUY: spendable USD %.2f below market minimum %.2f "
                "(free USD=%.2f, BTC exposure=%.2f/%.2f).",
                spend, min_cost, free_usd, exposure, max_exposure
            )
            return
        amount = float(exchange.amount_to_precision(symbol, spend / price))
        estimated_cost = amount * price
        if amount <= 0 or estimated_cost > max_order + 1e-8 or exposure + estimated_cost > max_exposure + 1e-8:
            log.warning("LIVE BLOCK BUY: rounded order would exceed a hard risk cap.")
            return
        if estimated_cost + 1e-8 < min_cost:
            log.info("LIVE BLOCK BUY: rounded quantity is below exchange minimum.")
            return

        state["pending_order"] = {
            "symbol": symbol, "side": "buy", "amount": amount,
            "max_usd": max_order, "created_at": datetime.now(timezone.utc).isoformat()
        }
        _save(state)
        order, order_id, filled, cost, fee_usd, fee_btc, fee_known = _submit_and_confirm(exchange, symbol, "buy", amount, price)
        if cost > max_order + 1e-8:
            raise RuntimeError("Confirmed BUY cost exceeded the USD 5 hard cap; pending order retained.")
        net_qty = max(0.0, filled - fee_btc)
        buy_time = datetime.now(timezone.utc).isoformat()
        if position:
            # A dust-only remainder has already passed through an emergency
            # exit. Treat a fresh BUY as a new active position for ATR trailing
            # state, rather than carrying the old trade's high-water mark.
            was_dust_only = bool(position.get("dust_only"))
            # Preserve each confirmed fill as its own lot; aggregate fields are
            # derived from those lots and remain available to existing risk logic.
            _append_buy_lot(position, net_qty=net_qty, cost_usd=cost, fee_usd=fee_usd,
                            fee_known=fee_known, order_id=order_id, created_at=buy_time)
            position["dust_topup_not_viable"] = False
            position["dust_only"] = False
            position["dust_exit_blocked_logged"] = False
            position.pop("dust_topup_not_viable_reason", None)
            if was_dust_only:
                # A confirmed BUY starts a new active trade lifecycle. Any
                # one-time dust consolidation allowance used by the prior
                # completed lifecycle must not permanently disable it here.
                position["dust_topup_attempted"] = False
                position.pop("dust_topup_attempted_at", None)
                position.pop("dust_topup_order_id", None)
                log.info("LIVE dust consolidation allowance reset for new position lifecycle after confirmed BUY.")
            atr_for_stop = float(atr or position.get("last_atr") or 0)
            fill_price = float(order.get("average") or price)
            if was_dust_only:
                # A dust-only remainder is the residue of a completed/forced
                # exit, not an active position with a valid trailing high-water
                # mark. Re-entry must start a fresh ATR stop at this new fill;
                # otherwise the old peak/stop can liquidate the new BUY instantly.
                position["peak_price"] = fill_price
                position["stop_price"] = (
                    fill_price - 2.0 * atr_for_stop if atr_for_stop > 0 else None
                )
                log.info(
                    "LIVE ATR state reset after dust reactivation: entry=%.2f peak=%.2f stop=%s atr=%.2f.",
                    fill_price, fill_price,
                    f"{position['stop_price']:.2f}" if position["stop_price"] is not None else "UNAVAILABLE",
                    atr_for_stop,
                )
            else:
                position["peak_price"] = max(float(position.get("peak_price") or 0), fill_price)
                if atr_for_stop > 0:
                    position["stop_price"] = max(
                        float(position.get("stop_price") or 0),
                        fill_price - 2.0 * atr_for_stop
                    )
            position["last_atr"] = atr_for_stop
            position["last_buy_at"] = buy_time
            position["order_id"] = order_id
        else:
            state["positions"][symbol] = {
                "qty": net_qty, "cost": cost,
                "entry_fee_usd": fee_usd if fee_known else None,
                "entry_fee_known": fee_known,
                "entry_price": float(order.get("average") or price),
                "peak_price": float(order.get("average") or price),
                "stop_price": float(order.get("average") or price) - 2.0 * float(atr) if float(atr or 0) > 0 else None,
                "last_atr": float(atr or 0),
                "last_buy_at": buy_time,
                "order_id": order_id,
                "lots": [],
            }
            _append_buy_lot(state["positions"][symbol], net_qty=net_qty, cost_usd=cost,
                            fee_usd=fee_usd, fee_known=fee_known,
                            order_id=order_id, created_at=buy_time)
        if fee_known:
            state["fees_paid_usd"] = float(state.get("fees_paid_usd") or 0) + fee_usd
        state["pending_order"] = None
        _save(state)
        log.info("LIVE BUY confirmed BTC/USD filled=%.10f cost=%.4f fee=%s net_BTC=%.10f order_id=%s",
                 filled, cost, f"{fee_usd:.4f} USD" if fee_known else "PENDING", net_qty, order_id)
        return

    if signal == "SELL":
        # Never sell pre-existing/manual BTC: a SELL requires a position recorded from a confirmed bot BUY.
        if not position:
            log.info("LIVE BLOCK SELL: no bot-owned BTC position is tracked; account BTC will not be touched.")
            return
        free_btc = float((balance.get("free") or {}).get("BTC") or 0)
        owned_btc = max(0.0, float(position.get("qty") or 0))
        # Keep a 0.1% quantity cushion because exchange precision rounding can
        # otherwise round a sell slightly above the USD 5 per-order ceiling.
        sellable_btc = min(free_btc, owned_btc, (max_order / price) * 0.999)
        amount_limits = (limits.get("amount") or {})
        min_amount = float(amount_limits.get("min") or 0.00001)
        try:
            # CCXT truncates SELL quantities to the exchange step. Check the
            # actual orderable amount, not just the raw BTC balance: a balance
            # can exceed min_amount while its truncated notional is below min_cost.
            amount = float(exchange.amount_to_precision(symbol, sellable_btc))
        except Exception as exc:
            # A sub-step balance can make CCXT raise instead of returning zero.
            # Continue through the minimum-size path so the one-time authorized
            # dust top-up can still run; never submit the unrepresentable SELL.
            log.info(
                "LIVE SELL quantity is below Binance.US precision (%s); checking authorized dust consolidation.",
                type(exc).__name__
            )
            amount = 0.0
        estimated_proceeds = amount * price
        if (sellable_btc + 1e-12 < min_amount or amount + 1e-12 < min_amount
                or amount <= 0 or estimated_proceeds + 1e-8 < min_cost):
            # One user-authorized, per-position top-up can make this bot-owned
            # lot tradable. The order itself must meet exchange minimums and
            # stay within the same USD 5 order / USD 25 exposure hard caps.
            if (os.getenv("DUST_TOPUP_ENABLED", "false").lower() == "true"
                    and not position.get("dust_topup_attempted")
                    and not position.get("dust_topup_not_viable")):
                topup_cap = min(max_order, HARD_MAX_ORDER_USD)
                free_usd = float((balance.get("free") or {}).get("USD") or 0)
                target_amount = max(min_amount * 1.05, (min_cost * 1.05) / price)
                try:
                    topup_amount = _amount_to_precision_ceil(exchange, symbol, target_amount, market)
                except Exception as exc:
                    log.warning("LIVE DUST TOP-UP blocked by quantity precision (%s); no order sent.", type(exc).__name__)
                    return
                topup_cost_estimate = topup_amount * price
                if (topup_amount <= 0 or topup_amount + 1e-12 < min_amount
                        or topup_cost_estimate + 1e-8 < min_cost
                        or topup_cost_estimate > topup_cap + 1e-8
                        or topup_cost_estimate > free_usd + 1e-8
                        or exposure + topup_cost_estimate > max_exposure + 1e-8):
                    log.warning(
                        "LIVE DUST TOP-UP blocked by exchange minimum, available USD, order cap, or exposure cap; "
                        "no order sent. estimate=%.4f free_usd=%.4f exposure=%.4f/%.2f.",
                        topup_cost_estimate, free_usd, exposure, max_exposure
                    )
                    return

                # Persist the one-attempt guard before sending. A rejection or
                # ambiguous response must never cause an automatic repeat buy.
                position["dust_topup_attempted"] = True
                position["dust_topup_attempted_at"] = datetime.now(timezone.utc).isoformat()
                state["pending_order"] = {
                    "symbol": symbol, "side": "buy", "amount": topup_amount,
                    "max_usd": topup_cap, "purpose": "authorized_dust_topup",
                    "created_at": datetime.now(timezone.utc).isoformat()
                }
                _save(state)
                order, order_id, filled, cost, fee_usd, fee_btc, fee_known = _submit_and_confirm(
                    exchange, symbol, "buy", topup_amount, price
                )
                if cost > topup_cap + 1e-8:
                    raise RuntimeError("Confirmed dust top-up BUY exceeded the USD 5 hard cap; pending order retained.")
                if exposure + cost > max_exposure + 1e-8:
                    raise RuntimeError("Confirmed dust top-up BUY exceeded the USD 25 exposure cap; pending order retained.")

                net_qty = max(0.0, filled - fee_btc)
                topup_time = datetime.now(timezone.utc).isoformat()
                _append_buy_lot(position, net_qty=net_qty, cost_usd=cost, fee_usd=fee_usd,
                                fee_known=fee_known, order_id=order_id, created_at=topup_time)
                position["last_buy_at"] = topup_time
                position["dust_topup_order_id"] = order_id
                position["dust_exit_blocked_logged"] = False
                if fee_known:
                    state["fees_paid_usd"] = float(state.get("fees_paid_usd") or 0) + fee_usd
                state["pending_order"] = None
                _save(state)
                log.warning(
                    "LIVE DUST TOP-UP confirmed for bot-owned BTC only: added %.10f BTC, cost USD %.4f, "
                    "fee %s, order_id=%s. Exit will be re-evaluated on the next scan.",
                    net_qty, cost, f"{fee_usd:.4f}" if fee_known else "PENDING", order_id
                )
                return

            if not position.get("dust_exit_blocked_logged"):
                log.warning("LIVE SELL remains blocked by exchange minimum: bot-owned BTC %.10f is below %.10f; "
                            "authorized top-up is unavailable or already attempted. Position remains tracked; "
                            "no manual BTC is used.", sellable_btc, min_amount)
                position["dust_exit_blocked_logged"] = True
                _save(state)
            return
        if amount + 1e-12 < min_amount or amount <= 0 or amount > sellable_btc + 1e-12 or estimated_proceeds > max_order + 1e-8:
            log.info("LIVE BLOCK SELL: no valid bot-owned BTC quantity within the USD %.2f per-order cap.", max_order)
            return
        if estimated_proceeds + 1e-8 < min_cost:
            log.info("LIVE BLOCK SELL: bot-owned quantity below Binance.US market minimum.")
            return

        # Prevent a partial exit from leaving an untradeable residual BTC lot.
        # If the maximum-sized partial would create dust, reduce this order so
        # the remaining bot-owned lot stays above both exchange minimums.
        # Never borrow or sell manual BTC to complete a bot-owned position.
        if amount < owned_btc - 1e-12:
            estimated_btc_fee = amount * MIN_ESTIMATED_EXIT_FEE_RATE
            residual_btc = max(0.0, owned_btc - amount - estimated_btc_fee)
            residual_value = residual_btc * price
            if residual_btc > 1e-12 and (residual_btc + 1e-12 < min_amount or residual_value + 1e-8 < min_cost):
                minimum_residual_raw = max(min_amount * 1.05, (min_cost / price) * 1.05)
                try:
                    # Round the residual UP to a real exchange amount step.
                    # Otherwise the next SELL truncates it down (e.g. 0.00002985
                    # -> 0.00002 BTC) and can fall below Binance.US min notional.
                    minimum_residual = _amount_to_precision_ceil(
                        exchange, symbol, minimum_residual_raw, market
                    )
                except Exception as exc:
                    log.warning(
                        "LIVE BLOCK SELL: cannot calculate a precision-safe residual (%s); no order sent.",
                        type(exc).__name__
                    )
                    return
                if (minimum_residual + 1e-12 < min_amount
                        or minimum_residual * price + 1e-8 < min_cost):
                    log.warning(
                        "LIVE BLOCK SELL: rounded residual %.10f BTC cannot meet exchange minimum; no order sent.",
                        minimum_residual
                    )
                    return
                safe_amount = max(0.0, (owned_btc - minimum_residual) / (1.0 + MIN_ESTIMATED_EXIT_FEE_RATE))
                try:
                    # A safe partial can be smaller than one exchange amount step.
                    # CCXT raises InvalidOrder for that sub-step quantity. Do not
                    # return here: an emergency ATR exit must still evaluate the
                    # maximum valid bot-owned slice below; a normal exit will fail
                    # the minimum checks and remain safely blocked.
                    candidate_amount = min(sellable_btc, safe_amount)
                    amount = (
                        float(exchange.amount_to_precision(symbol, candidate_amount))
                        if candidate_amount > 0 else 0.0
                    )
                except Exception as exc:
                    log.warning(
                        "LIVE SELL partial size is below exchange precision (%s); "
                        "evaluating emergency valid-slice fallback when applicable.",
                        type(exc).__name__
                    )
                    amount = 0.0
                estimated_proceeds = amount * price
                residual_btc = max(0.0, owned_btc - amount - amount * MIN_ESTIMATED_EXIT_FEE_RATE)
                residual_value = residual_btc * price
                if (amount + 1e-12 < min_amount or amount <= 0 or estimated_proceeds + 1e-8 < min_cost
                        or estimated_proceeds > max_order + 1e-8
                        or residual_btc + 1e-12 < min_amount or residual_value + 1e-8 < min_cost):
                    if not force_exit:
                        log.warning(
                            "LIVE BLOCK SELL: refusing a normal partial exit that would leave dust; "
                            "owned=%.10f free=%.10f sellable=%.10f rounded=%.10f.",
                            owned_btc, free_btc, sellable_btc, amount
                        )
                        return
                    # If every safe partial leaves an untradeable remainder,
                    # do not strand the entire position during an emergency
                    # ATR exit. Sell only the exchange-valid, bot-owned slice
                    # and explicitly track the residual dust. Never round up
                    # beyond bot-owned inventory or consume manual BTC.
                    fallback_amount = float(exchange.amount_to_precision(symbol, sellable_btc))
                    fallback_proceeds = fallback_amount * price
                    fallback_residual = max(
                        0.0, owned_btc - fallback_amount
                        - fallback_amount * MIN_ESTIMATED_EXIT_FEE_RATE
                    )
                    if (fallback_amount + 1e-12 < min_amount or fallback_amount <= 0
                            or fallback_amount > sellable_btc + 1e-12
                            or fallback_proceeds + 1e-8 < min_cost
                            or fallback_proceeds > max_order + 1e-8
                            or fallback_residual <= 1e-12):
                        log.warning(
                            "LIVE BLOCK SELL: no valid bot-owned slice; owned=%.10f free=%.10f "
                            "sellable=%.10f rounded=%.10f residual=%.10f.",
                            owned_btc, free_btc, sellable_btc, fallback_amount, fallback_residual
                        )
                        return
                    amount = fallback_amount
                    estimated_proceeds = fallback_proceeds
                    residual_btc = fallback_residual
                    residual_value = residual_btc * price
                    position["dust_topup_not_viable"] = True
                    position["dust_topup_not_viable_reason"] = "precision_limited_residual"
                    log.warning(
                        "LIVE SELL proceeding with maximum valid bot-owned slice; precision dust "
                        "will remain tracked (sold_usd=%.4f residual_btc=%.10f residual_usd=%.4f).",
                        estimated_proceeds, residual_btc, residual_value
                    )
                else:
                    log.info("LIVE SELL resized to preserve tradable BTC remainder: order_usd=%.4f remaining_btc=%.10f remaining_usd=%.4f.", estimated_proceeds, residual_btc, residual_value)

        # Normal exits require at least 2% estimated NET profit after entry/exit fees and slippage.
        # The ATR protective stop remains an emergency exception to avoid holding through a deeper loss.
        if not position.get("entry_fee_known") or position.get("entry_fee_usd") is None:
            log.warning("LIVE BLOCK SELL: entry commission is unknown; refusing to sell until cost basis is reconciled.")
            return
        owned_cost = float(position.get("cost") or 0)
        entry_fee_total = float(position.get("entry_fee_usd") or 0)
        if owned_btc <= 0 or owned_cost <= 0:
            log.warning("LIVE BLOCK SELL: invalid bot-owned cost basis; refusing market exit.")
            return
        fifo_preview = _fifo_cost_allocation(position, amount, mutate=False)
        allocated_cost = fifo_preview["entry_cost_usd"]
        allocated_entry_fee = fifo_preview["entry_fee_usd"]
        if not fifo_preview["entry_fee_known"] or allocated_entry_fee is None:
            log.warning("LIVE BLOCK SELL: FIFO lot entry commission is unknown; refusing to claim a net result.")
            return
        observed_entry_fee_rate = entry_fee_total / owned_cost
        estimated_exit_fee_rate = max(MIN_ESTIMATED_EXIT_FEE_RATE, observed_entry_fee_rate * SELL_FEE_SAFETY_MULTIPLIER)
        estimated_net_proceeds = estimated_proceeds * (1.0 - estimated_exit_fee_rate) * (1.0 - SELL_SLIPPAGE_BUFFER_RATE)
        required_cost_basis = allocated_cost + allocated_entry_fee
        minimum_net_profit = required_cost_basis * 0.02
        required_net_proceeds = required_cost_basis + minimum_net_profit
        if estimated_net_proceeds + 1e-8 < required_net_proceeds and not force_exit:
            target_price = required_net_proceeds / max(amount * (1.0 - estimated_exit_fee_rate) * (1.0 - SELL_SLIPPAGE_BUFFER_RATE), 1e-12)
            estimated_profit = estimated_net_proceeds - required_cost_basis
            log.warning(
                "LIVE BLOCK SELL: net profit below 2%% target. estimated_net=%.4f cost_basis=%.4f "
                "estimated_profit=%.4f required_profit=%.4f target_price=%.2f current=%.2f.",
                estimated_net_proceeds, required_cost_basis, estimated_profit,
                minimum_net_profit, target_price, price
            )
            return
        if force_exit and estimated_net_proceeds + 1e-8 < required_net_proceeds:
            log.warning(
                "LIVE ATR STOP OVERRIDE: emergency protective exit; estimated net profit %.4f "
                "is below the normal 2%% target %.4f.",
                estimated_net_proceeds - required_cost_basis, minimum_net_profit
            )

        state["pending_order"] = {
            "symbol": symbol, "side": "sell", "amount": amount,
            "max_usd": max_order, "created_at": datetime.now(timezone.utc).isoformat()
        }
        _save(state)
        order, order_id, filled, proceeds, fee_usd, fee_btc, fee_known = _submit_and_confirm(exchange, symbol, "sell", amount, price)
        if proceeds > max_order + 1e-8:
            raise RuntimeError("Confirmed SELL proceeds exceeded the USD 5 hard cap; pending order retained.")
        if position:
            disposed_qty = filled + fee_btc
            fifo_result = _fifo_cost_allocation(position, disposed_qty, mutate=True)
            entry_cost = fifo_result["entry_cost_usd"]
            allocated_entry_fee = fifo_result["entry_fee_usd"]
            entry_fee_known = fifo_result["entry_fee_known"]
            remaining = max(0.0, float(position.get("qty") or 0))
            if remaining > 1e-12:
                if (position.get("dust_topup_not_viable")
                        and (remaining + 1e-12 < float(((limits.get("amount") or {}).get("min")) or 0.00001)
                             or remaining * price + 1e-8 < min_cost)):
                    position["dust_only"] = True
            else:
                state["positions"].pop(symbol, None)
            lot_allocations, realized_pnl = _allocate_sale_proceeds_to_lots(
                fifo_result, proceeds, fee_usd, fee_known, filled, disposed_qty
            )
            fees_complete = realized_pnl is not None
            if fee_known:
                state["fees_paid_usd"] = float(state.get("fees_paid_usd") or 0) + fee_usd
            if realized_pnl is not None:
                state["realized_pnl_usd"] = float(state.get("realized_pnl_usd") or 0) + realized_pnl
            state.setdefault("closed_trades", []).append({
                "time": datetime.now(timezone.utc).isoformat(), "order_id": order_id,
                "gross_proceeds_usd": proceeds, "sell_fee_usd": fee_usd if fee_known else None,
                "entry_cost_usd": entry_cost,
                "entry_fee_usd": allocated_entry_fee if entry_fee_known else None,
                "net_profit_usd": realized_pnl, "fee_complete": fees_complete,
                "accounting_method": "FIFO",
                "lot_allocations": lot_allocations,
            })
            state["closed_trades"] = state["closed_trades"][-100:]
        else:
            realized_pnl = None
        state["pending_order"] = None
        _save(state)
        log.info(
            "LIVE SELL confirmed BTC/USD filled=%.10f gross=%.4f fee=%s net_proceeds=%s net_realized_pnl=%s order_id=%s",
            filled, proceeds, f"{fee_usd:.4f} USD" if fee_known else "PENDING",
            f"{proceeds-fee_usd:.4f}" if fee_known else "PENDING",
            "PENDING FEE DATA" if realized_pnl is None else f"{realized_pnl:.4f}", order_id
        )
        return

    log.info("LIVE HOLD BTC/USD: no order for signal %s.", signal)

def monitor_position(exchange, symbol):
    """Check bot-owned position exits against live ticker on every worker poll."""
    if os.getenv("LIVE_TRADING", "false").lower() != "true" or symbol != "BTC/USD":
        return
    state = _read()
    position = (state.get("positions") or {}).get(symbol)
    if not position:
        return
    ticker = exchange.fetch_ticker(symbol)
    price = float(ticker.get("last") or 0)
    if price <= 0:
        log.warning("LIVE position monitor: invalid ticker price; no order attempted.")
        return
    atr = float(position.get("last_atr") or 0)
    process_signal(exchange, symbol, "WAIT", price, atr=atr)
