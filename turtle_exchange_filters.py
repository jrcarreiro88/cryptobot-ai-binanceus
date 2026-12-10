"""Runtime validation of Binance.US Spot market-order quantity/notional filters.

Rules are read from CCXT market.info (Binance.US /api/v3/exchangeInfo).
Account-specific MAX_ASSET limits are supplied separately from /api/v3/myFilters.
This module never increases a strategy's risk budget to satisfy an exchange minimum.
"""
from decimal import Decimal, InvalidOperation, ROUND_DOWN


def _d(value, default="0"):
    try:
        return Decimal(str(value if value is not None else default))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def _filters(market):
    info = (market or {}).get("info") or {}
    return {item.get("filterType"): item for item in info.get("filters", [])
            if isinstance(item, dict) and item.get("filterType")}


def extract_market_rules(market):
    info = (market or {}).get("info") or {}
    filters = _filters(market)
    market_lot = filters.get("MARKET_LOT_SIZE") or {}
    lot = market_lot
    if not lot or (_d(lot.get("stepSize")) == 0 and _d(lot.get("minQty")) == 0 and _d(lot.get("maxQty")) == 0):
        lot = filters.get("LOT_SIZE") or {}
    min_notional = Decimal("0")
    apply_min = False
    mn = filters.get("MIN_NOTIONAL") or {}
    if mn and str(mn.get("applyToMarket", "true")).lower() == "true":
        min_notional = max(min_notional, _d(mn.get("minNotional")))
        apply_min = True
    nt = filters.get("NOTIONAL") or {}
    if nt and str(nt.get("applyMinToMarket", "false")).lower() == "true":
        min_notional = max(min_notional, _d(nt.get("minNotional")))
        apply_min = True
    max_notional = None
    if nt and str(nt.get("applyMaxToMarket", "false")).lower() == "true":
        max_notional = _d(nt.get("maxNotional"))
    return {
        "symbol": (market or {}).get("symbol"),
        "status": info.get("status"),
        "base_asset": info.get("baseAsset") or (market or {}).get("base"),
        "quote_asset": info.get("quoteAsset") or (market or {}).get("quote"),
        "min_qty": _d(lot.get("minQty")),
        "max_qty": _d(lot.get("maxQty")),
        "step_size": _d(lot.get("stepSize")),
        "min_notional": min_notional if apply_min else Decimal("0"),
        "max_notional": max_notional,
        "tick_size": _d((filters.get("PRICE_FILTER") or {}).get("tickSize")),
        "market_order_allowed": "MARKET" in (info.get("orderTypes") or []),
        "spot_allowed": info.get("isSpotTradingAllowed", True),
    }


def validate_market_order(quantity, price, market, account_filters=None):
    """Validate a base-quantity MARKET order; return a rounded-down quantity and reasons."""
    rules = extract_market_rules(market)
    qty, px = _d(quantity), _d(price)
    reasons = []
    step = rules["step_size"]
    if step > 0:
        qty = (qty / step).to_integral_value(rounding=ROUND_DOWN) * step
    notional = qty * px
    if rules["status"] not in (None, "TRADING"):
        reasons.append("SYMBOL_NOT_TRADING")
    if not rules["spot_allowed"]:
        reasons.append("SPOT_NOT_ALLOWED")
    if not rules["market_order_allowed"]:
        reasons.append("MARKET_ORDER_NOT_ALLOWED")
    if qty <= 0 or qty < rules["min_qty"]:
        reasons.append("MIN_QTY")
    if rules["max_qty"] > 0 and qty > rules["max_qty"]:
        reasons.append("MAX_QTY")
    if step > 0 and qty % step != 0:
        reasons.append("STEP_SIZE")
    if px <= 0:
        reasons.append("INVALID_REFERENCE_PRICE")
    if rules["min_notional"] > 0 and notional < rules["min_notional"]:
        reasons.append("MIN_NOTIONAL")
    if rules["max_notional"] is not None and notional > rules["max_notional"]:
        reasons.append("MAX_NOTIONAL")

    # Binance.US added account-specific MAX_ASSET in /api/v3/myFilters.
    for item in account_filters or []:
        if item.get("filterType") != "MAX_ASSET":
            continue
        asset = item.get("asset")
        limit = _d(item.get("limit"))
        measured = qty if asset == rules["base_asset"] else notional if asset == rules["quote_asset"] else None
        if measured is not None and limit > 0 and measured > limit:
            reasons.append("MAX_ASSET")

    return {
        "valid": not reasons,
        "quantity": qty,
        "notional": notional,
        "reasons": reasons,
        "rules": rules,
    }

def fetch_account_filters(exchange, symbol="BTC/USD"):
    """Fetch Binance.US account-specific filters; fail closed on missing/invalid data."""
    method = getattr(exchange, "private_get_my_filters", None)
    if not callable(method):
        raise RuntimeError("CCXT Binance.US private_get_my_filters endpoint is unavailable.")
    market = exchange.market(symbol)
    market_id = (market or {}).get("id")
    if not market_id:
        raise RuntimeError("Cannot resolve Binance.US market ID for account-filter lookup.")
    response = method({"symbol": market_id})
    if not isinstance(response, dict):
        raise RuntimeError("Binance.US myFilters returned an invalid response.")
    asset_filters = response.get("assetFilters")
    symbol_filters = response.get("symbolFilters")
    exchange_filters = response.get("exchangeFilters")
    if not all(isinstance(value, list) for value in (asset_filters, symbol_filters, exchange_filters)):
        raise RuntimeError("Binance.US myFilters response is incomplete; refusing live order validation.")
    # MAX_ASSET is account-specific. Preserve the other groups for audit/logging
    # while exposing the asset filters in the shape accepted by validate_market_order.
    return {
        "asset_filters": asset_filters,
        "symbol_filters": symbol_filters,
        "exchange_filters": exchange_filters,
        "rate_limits": response.get("rateLimits", []),
    }
