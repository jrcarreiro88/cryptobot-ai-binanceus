import hashlib
import hmac
import json
import requests
import sqlite3
import time
import unittest
from decimal import Decimal
from unittest.mock import Mock, patch

from live_trader import (
    BinanceAPIError, BinanceExecutionUnknown, BinanceUS, TIME_SYNC_INTERVAL_SECONDS,
    autonomous_entry_plan, candle_pattern_summary,
    ceil_to_step, fetch_closed_candles, floor_to_step, maybe_ai_trade, recent_trade_memory,
    recover_ai_exit, request_ai_exit, activate_pine_breakeven,
    manage_pine_position, validate_account_trading_permission,
)

class PineLivePositionManagementTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("CREATE TABLE live_state (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
        self.con.execute("INSERT INTO live_state(id,payload) VALUES(1,'{}')")
        self.con.execute(
            "CREATE TABLE live_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, payload TEXT)"
        )

    def tearDown(self):
        self.con.close()

    def test_breakeven_replaces_exchange_oco_with_stop_at_signal_entry(self):
        class Api:
            rules = {}
            def __init__(self):
                self.old_status = "EXECUTING"
                self.new_oco = None
                self.calls = []
            def ticker_price(self):
                return Decimal("105")
            def get_oco(self, client_id):
                if client_id == "old-oco":
                    return {"listOrderStatus": self.old_status, "orders": []}
                if client_id.startswith("beoco-"):
                    if self.new_oco is not None:
                        return self.new_oco
                    raise BinanceAPIError(404, {"code": -2013})
                raise AssertionError(client_id)
            def cancel_oco(self, client_id):
                self.calls.append(("cancel", client_id))
                self.old_status = "ALL_DONE"
                return {}
            def get_order_by_id(self, order_id):
                return {"orderId": order_id, "executedQty": "0", "cummulativeQuoteQty": "0"}
            def create_oco_sell(self, quantity, target, stop, client_id):
                self.calls.append(("create", quantity, target, stop, client_id))
                self.new_oco = {
                    "orderListId": 22, "listOrderStatus": "EXECUTING",
                    "orders": [{"orderId": 220}, {"orderId": 221}],
                }
                return self.new_oco

        position = {
            "strategy_id": "BTC_1M_SPOT_BLUE_MIDLINE_15",
            "entry": 100.0, "breakeven_stop_price": 100.0,
            "qty": 0.001, "target": 110.0, "stop": 90.0,
            "oco_list_id": 11, "oco_client_id": "old-oco",
            "oco_order_ids": [110, 111], "breakeven_active": False,
        }
        state = {"position": position, "daily_pnl": 0.0}
        api = Api()
        rules = {"tick_size": Decimal("0.01")}

        activate_pine_breakeven(api, self.con, state, rules, 123456)

        self.assertTrue(position["breakeven_active"])
        self.assertEqual(position["stop"], 100.0)
        self.assertEqual(position["oco_client_id"], api.calls[1][4])
        self.assertEqual(position["oco_order_ids"], [220, 221])
        self.assertIsNone(position["pending_breakeven_oco"])
        self.assertEqual(api.calls[0], ("cancel", "old-oco"))
        self.assertEqual(api.calls[1][0], "create")
        self.assertEqual(api.calls[1][3], Decimal("100"))

    def test_midline_exit_requests_position_close(self):
        position = {
            "strategy_id": "BTC_1M_SPOT_BLUE_MIDLINE_15",
            "entry": 100.0, "qty": 0.001, "target": 110.0, "stop": 90.0,
        }
        state = {"position": position}
        with patch("live_trader.request_ai_exit") as exit_request:
            manage_pine_position(
                None, self.con, state, {}, {"exit_signal": "SELL", "reason": "crossunder"}, 456
            )
        exit_request.assert_called_once_with(None, self.con, state, 456, "crossunder")


class DecimalRuleTests(unittest.TestCase):
    def test_floor_quantity_to_exchange_step(self):
        self.assertEqual(floor_to_step(Decimal("0.00123456"), Decimal("0.00001")), Decimal("0.00123"))

    def test_round_target_up_to_tick(self):
        self.assertEqual(ceil_to_step(Decimal("102.001"), Decimal("0.01")), Decimal("102.01"))

    def test_round_stop_down_to_tick(self):
        self.assertEqual(floor_to_step(Decimal("98.009"), Decimal("0.01")), Decimal("98.00"))

    def test_invalid_step_rejected(self):
        with self.assertRaises(ValueError):
            floor_to_step(Decimal("1"), Decimal("0"))

class AccountPermissionTests(unittest.TestCase):
    def test_account_can_withdraw_flag_does_not_block_spot_bot(self):
        # Binance.US canWithdraw in /api/v3/account describes account capability,
        # not the permission scope granted to this API key.
        validate_account_trading_permission({"canTrade": True, "canWithdraw": True})

    def test_account_without_trading_permission_is_blocked(self):
        with self.assertRaisesRegex(RuntimeError, "canTrade=false"):
            validate_account_trading_permission({"canTrade": False, "canWithdraw": False})


class BinanceRequestCompatibilityTests(unittest.TestCase):
    def test_open_oco_lists_omits_unsupported_symbol_parameter(self):
        api = BinanceUS("key", "secret")
        api._request = Mock(return_value=[])

        self.assertEqual(api.open_oco_lists(), [])
        api._request.assert_called_once_with(
            "GET", "/api/v3/openOrderList", {}, signed=True
        )

    def test_signed_post_uses_the_exact_percent_encoded_payload_for_hmac(self):
        api = BinanceUS("test-api-key", "test-secret")
        api.last_sync_monotonic = time.monotonic()
        response = Mock()
        response.ok = True
        response.status_code = 200
        response.json.return_value = {"status": "ok"}
        api.session.request = Mock(return_value=response)

        with patch("live_trader.time.time", return_value=1700000000):
            result = api._request(
                "POST", "/api/v3/order",
                {"symbol": "BTC USD", "newClientOrderId": "bot+test"},
                signed=True,
            )

        self.assertEqual(result, {"status": "ok"})
        args, kwargs = api.session.request.call_args
        self.assertEqual(args[0], "POST")
        body = kwargs["data"]
        payload, signature = body.rsplit("&signature=", 1)
        expected = hmac.new(b"test-secret", payload.encode(), hashlib.sha256).hexdigest()
        self.assertEqual(signature, expected)
        self.assertIn("symbol=BTC+USD", payload)
        self.assertIn("newClientOrderId=bot%2Btest", payload)
        self.assertEqual(kwargs["headers"]["Content-Type"], "application/x-www-form-urlencoded")

    def test_signed_request_resyncs_after_1021_and_retries_same_client_id_once(self):
        api = BinanceUS("test-api-key", "test-secret")
        api.last_sync_monotonic = time.monotonic()

        rejected = Mock()
        rejected.ok = False
        rejected.status_code = 400
        rejected.json.return_value = {"code": -1021, "msg": "Invalid timestamp"}

        server_time = Mock()
        server_time.ok = True
        server_time.status_code = 200
        server_time.json.return_value = {"serverTime": 1700000002500}

        accepted = Mock()
        accepted.ok = True
        accepted.status_code = 200
        accepted.json.return_value = {"status": "ok"}

        api.session.request = Mock(side_effect=[rejected, server_time, accepted])
        clock_values = iter([1700000000.0, 1700000001.0, 1700000003.0])
        with patch(
            "live_trader.time.time",
            side_effect=lambda: next(clock_values, 1700000004.0),
        ):
            result = api._request(
                "POST", "/api/v3/order",
                {"symbol": "BTCUSD", "newClientOrderId": "cbuy-same-signal"},
                signed=True,
            )

        self.assertEqual(result, {"status": "ok"})
        self.assertEqual(api.session.request.call_count, 3)
        post_calls = [
            call for call in api.session.request.call_args_list
            if call.args[0] == "POST"
        ]
        self.assertEqual(len(post_calls), 2)
        first_payload = post_calls[0].kwargs["data"].split("&signature=")[0]
        second_payload = post_calls[1].kwargs["data"].split("&signature=")[0]
        self.assertIn("newClientOrderId=cbuy-same-signal", first_payload)
        self.assertIn("newClientOrderId=cbuy-same-signal", second_payload)
        self.assertIn("timestamp=1700000000000", first_payload)
        self.assertIn("timestamp=1700000004500", second_payload)
        self.assertEqual(api.time_offset_ms, 500)

    def test_signed_order_timeout_is_never_retried_automatically(self):
        api = BinanceUS("test-api-key", "test-secret")
        api.last_sync_monotonic = time.monotonic()
        api.session.request = Mock(side_effect=requests.Timeout("response timed out"))

        with self.assertRaises(requests.Timeout):
            api._request(
                "POST", "/api/v3/order",
                {"symbol": "BTCUSD", "newClientOrderId": "cbuy-persisted-id"},
                signed=True,
            )

        api.session.request.assert_called_once()

    def test_unknown_execution_responses_are_not_treated_as_definitive_rejections(self):
        for status_code, payload in (
            (502, {"message": "Bad gateway"}),
            (504, {"code": -1007, "msg": "Execution status unknown"}),
            (400, {"code": -1006, "msg": "Execution status unknown"}),
        ):
            with self.subTest(status_code=status_code, payload=payload):
                api = BinanceUS("test-api-key", "test-secret")
                api.last_sync_monotonic = time.monotonic()
                response = Mock()
                response.ok = False
                response.status_code = status_code
                response.json.return_value = payload
                api.session.request = Mock(return_value=response)

                with self.assertRaises(BinanceExecutionUnknown):
                    api._request(
                        "POST", "/api/v3/order",
                        {"symbol": "BTCUSD", "newClientOrderId": "cbuy-persisted-id"},
                        signed=True,
                    )

                api.session.request.assert_called_once()

    def test_clock_is_refreshed_after_fifteen_minutes_before_signed_request(self):
        api = BinanceUS("test-api-key", "test-secret")
        stale_sync = time.monotonic() - TIME_SYNC_INTERVAL_SECONDS - 1
        api.last_sync_monotonic = stale_sync
        api.last_sync_attempt_monotonic = stale_sync

        response = Mock()
        response.ok = True
        response.status_code = 200
        response.json.return_value = {"account": "ok"}
        api.session.request = Mock(return_value=response)

        with patch.object(api, "sync_time") as sync_time:
            self.assertEqual(api._request("GET", "/api/v3/account", signed=True), {"account": "ok"})

        sync_time.assert_called_once()
        api.session.request.assert_called_once()

    def test_signed_request_is_blocked_after_recent_failed_clock_sync(self):
        api = BinanceUS("test-api-key", "test-secret")
        now = time.monotonic()
        api.last_sync_monotonic = now - TIME_SYNC_INTERVAL_SECONDS - 120
        api.last_sync_attempt_monotonic = now - 1
        api.session.request = Mock()

        with self.assertRaisesRegex(RuntimeError, "sincronização do relógio"):
            api._request("POST", "/api/v3/order", {"symbol": "BTCUSD"}, signed=True)

        api.session.request.assert_not_called()

    def test_exchange_info_reads_current_permission_sets_and_market_buy_flags(self):
        api = BinanceUS("key", "secret")
        api._request = Mock(return_value={
            "symbols": [{
                "symbol": "BTCUSD", "baseAsset": "BTC", "quoteAsset": "USD",
                "status": "TRADING", "isSpotTradingAllowed": True,
                "quoteOrderQtyMarketAllowed": True,
                "permissionSets": [["SPOT"], ["TRD_GRP_004"]],
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001"},
                    {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.000001", "minQty": "0.000001"},
                    {"filterType": "NOTIONAL", "minNotional": "1", "applyMinToMarket": True,
                     "maxNotional": "100000", "applyMaxToMarket": True},
                ],
            }]
        })
        rules = api.exchange_info()
        self.assertEqual(rules["permission_sets"], [["SPOT"], ["TRD_GRP_004"]])
        self.assertEqual(rules["min_notional"], Decimal("1"))
        self.assertEqual(rules["market_max_notional"], Decimal("100000"))
        self.assertEqual(rules["step_size"], Decimal("0.00001"))

    def test_wrong_market_pair_is_rejected(self):
        api = BinanceUS("key", "secret")
        api._request = Mock(return_value={
            "symbols": [{
                "symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT",
                "status": "TRADING", "isSpotTradingAllowed": True,
                "quoteOrderQtyMarketAllowed": True, "filters": [],
            }]
        })
        with self.assertRaisesRegex(RuntimeError, "Par inesperado"):
            api.exchange_info()

class MarketFilterSemanticsTests(unittest.TestCase):
    def test_notional_minimum_is_ignored_for_market_when_flag_is_false(self):
        api = BinanceUS("key", "secret")
        api._request = Mock(return_value={"symbols": [{
            "symbol": "BTCUSD", "baseAsset": "BTC", "quoteAsset": "USD",
            "status": "TRADING", "isSpotTradingAllowed": True,
            "quoteOrderQtyMarketAllowed": True,
            "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                {"filterType": "LOT_SIZE", "stepSize": "0.00001", "minQty": "0.00001"},
                {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.000001", "minQty": "0.000001"},
                {"filterType": "MIN_NOTIONAL", "minNotional": "10", "applyToMarket": False},
            ],
        }]})
        rules=api.exchange_info()
        self.assertEqual(rules["min_notional"],Decimal("0"))
        self.assertEqual(rules["market_step_size"],Decimal("0.000001"))

    def test_market_quote_order_support_must_be_explicit(self):
        api=BinanceUS("key","secret")
        api._request=Mock(return_value={"symbols":[{
            "symbol":"BTCUSD","baseAsset":"BTC","quoteAsset":"USD","status":"TRADING",
            "isSpotTradingAllowed":True,"filters":[
                {"filterType":"PRICE_FILTER","tickSize":"0.01"},
                {"filterType":"LOT_SIZE","stepSize":"0.00001"},
            ],
        }]})
        with self.assertRaisesRegex(RuntimeError,"quoteOrderQty"):
            api.exchange_info()


class IntradayStrategyDiagnosticsTests(unittest.TestCase):
    def test_strategy_returns_per_condition_diagnostics_even_when_holding(self):
        from neo_wilder_strategy import analyze
        def candles(n, step, base):
            out=[]
            for i in range(n):
                ts=1700000000000+i*step
                close=base+((i%17)-8)*0.8
                op=close-0.25
                out.append([ts,op,close+0.6,close-0.6,close,10.0+i%5])
            return out
        result=analyze(candles(300,300000,42000),candles(120,900000,42000),
                       candles(100,86400000,42000))
        self.assertIn(result["signal"],("BUY","HOLD"))
        self.assertIn("diagnostics",result)
        for key in ("daily_sma50","market_structure","liquidity_sweep","poc","vwap","order_block","bullish_reversal_5m"):
            self.assertIn(key,result["diagnostics"])
        self.assertIn("confluences",result)


class AiTradeGateIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("CREATE TABLE live_state (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
        self.con.execute("INSERT INTO live_state(id,payload) VALUES(1,'{}')")
        self.con.execute(
            "CREATE TABLE live_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, payload TEXT)"
        )

    def tearDown(self):
        self.con.close()

    def test_recent_trade_memory_contains_only_completed_sell_summaries(self):
        for kind, pnl in (("ANALYSIS", 0), ("LIVE_SELL", 1.25), ("LIVE_SELL", -0.5)):
            self.con.execute(
                "INSERT INTO live_events(ts,kind,payload) VALUES('now',?,?)",
                (kind, json.dumps({"net_pnl": pnl, "setup_type": "test"})),
            )

        self.assertEqual(
            recent_trade_memory(self.con),
            [
                {"setup_type": "test", "net_pnl": 1.25},
                {"setup_type": "test", "net_pnl": -0.5},
            ],
        )

    def test_ai_can_open_without_strategy_buy_but_uses_fixed_risk_plan(self):
        class Gate:
            model = "test-model"

            def decide(self, context, memory):
                self.context = context
                return {"decision": "BUY", "reason": "Multi-timeframe setup"}

        rows = []
        for index in range(20):
            close = 100 + index * 0.05
            rows.append([index * 300000, close, close + 0.5, close - 0.5, close, 10])
        candles = {interval: rows for interval in ("1m", "5m", "15m", "1h", "4h", "1d", "1w")}
        analysis = {"signal": "HOLD", "trading_date": "2026-12-12"}
        state = {"daily_pnl": 0.0, "last_bar": 0}
        gate = Gate()
        with patch("live_trader.maybe_enter") as enter:
            maybe_ai_trade(None, self.con, state, {}, analysis, candles, 123, gate)

        entry = enter.call_args.args[4]
        self.assertEqual(entry["setup_type"], "AI_AUTONOMOUS")
        self.assertEqual(entry["reward_risk"], 2.0)
        self.assertLess(entry["stop_price"], entry["entry_price"])
        self.assertEqual(enter.call_args.kwargs["ai_authorized"], True)
        self.assertIn("1w", gate.context["candlesticks"])

    def test_ai_api_error_fails_closed_for_bar(self):
        class BrokenGate:
            model = "test-model"

            def decide(self, context, memory):
                raise RuntimeError("provider unavailable")

        rows = [[index, 100, 101, 99, 100, 10] for index in range(20)]
        candles = {interval: rows for interval in ("1m", "5m", "15m", "1h", "4h", "1d", "1w")}
        state = {"daily_pnl": 0.0, "last_bar": 0}
        maybe_ai_trade(None, self.con, state, {}, {}, candles, 456, BrokenGate())

        saved = json.loads(self.con.execute("SELECT payload FROM live_state WHERE id=1").fetchone()[0])
        event = self.con.execute(
            "SELECT kind,payload FROM live_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(saved["last_ai_bar"], 456)
        self.assertEqual(event[0], "AI_AUTONOMOUS_ERROR")

    def test_ai_sell_cancels_oco_before_market_exit(self):
        class Gate:
            model = "test-model"

            def decide(self, context, memory):
                return {"decision": "SELL", "reason": "Exit conditions"}

        class Api:
            rules = {
                "step_size": Decimal("0.000001"),
                "market_step_size": Decimal("0.000001"),
                "min_qty": Decimal("0.000001"),
                "market_min_qty": Decimal("0.000001"),
                "min_notional": Decimal("1"),
            }

            def __init__(self):
                self.status = "EXECUTING"
                self.calls = []

            def get_oco(self, _client_id):
                return {"listOrderStatus": self.status}

            def cancel_oco(self, _client_id):
                self.calls.append("cancel")
                self.status = "ALL_DONE"

            def get_order_by_id(self, order_id):
                return {"orderId": order_id, "executedQty": "0", "cummulativeQuoteQty": "0"}

            def my_trades(self, _order_id):
                return []

            def get_order(self, _client_id):
                raise BinanceAPIError(400, {"code": -2013})

            def account(self):
                return {}

            def free_balance(self, _account, asset):
                self.assert_asset = asset
                return Decimal("0.001")

            def ticker_price(self):
                return Decimal("110000")

            def market_sell(self, _quantity, _client_id):
                self.calls.append("market_sell")
                return {
                    "orderId": 99, "executedQty": "0.001",
                    "cummulativeQuoteQty": "110",
                }

        rows = [[index, 100, 101, 99, 100, 10] for index in range(20)]
        candles = {interval: rows for interval in ("1m", "5m", "15m", "1h", "4h", "1d", "1w")}
        position = {
            "entry": 100, "qty": 0.001, "quoteCost": 100, "entry_fee_quote": 0.1,
            "stop": 98, "target": 104, "oco_list_id": 1, "oco_client_id": "oco-test",
            "oco_order_ids": [10, 11], "session_id": "2026-12-12",
        }
        state = {"daily_pnl": 0.0, "position": position}
        api = Api()
        maybe_ai_trade(api, self.con, state, api.rules, {}, candles, 789, Gate())

        self.assertEqual(api.calls, ["cancel", "market_sell"])
        self.assertIsNone(state["position"])
        self.assertIsNone(state.get("pending_ai_exit"))
        self.assertAlmostEqual(state["daily_pnl"], 9.9)
        self.assertEqual(api.assert_asset, "BTC")

    def test_ai_sell_waits_when_oco_cancellation_is_unconfirmed(self):
        class Api:
            rules = {}

            def __init__(self):
                self.market_sell_called = False

            def get_oco(self, _client_id):
                return {"listOrderStatus": "EXECUTING"}

            def cancel_oco(self, _client_id):
                return {}

            def market_sell(self, *_args):
                self.market_sell_called = True
                return {}

        position = {
            "qty": 0.001, "quoteCost": 100, "entry_fee_quote": 0,
            "oco_list_id": 1, "oco_client_id": "oco-test", "oco_order_ids": [10, 11],
        }
        state = {"daily_pnl": 0.0, "position": position}
        api = Api()
        request_ai_exit(api, self.con, state, 789, "AI requested exit")

        self.assertFalse(api.market_sell_called)
        self.assertIsNotNone(state.get("pending_ai_exit"))
        self.assertIs(state["position"], position)

    def test_ambiguous_ai_sell_is_not_blindly_retried(self):
        class Api:
            rules = {
                "step_size": Decimal("0.000001"),
                "market_step_size": Decimal("0.000001"),
                "min_qty": Decimal("0.000001"),
                "market_min_qty": Decimal("0.000001"),
                "min_notional": Decimal("1"),
            }

            def __init__(self):
                self.status = "EXECUTING"
                self.sell_attempts = 0

            def get_oco(self, _client_id):
                return {"listOrderStatus": self.status}

            def cancel_oco(self, _client_id):
                self.status = "ALL_DONE"

            def get_order_by_id(self, order_id):
                return {"orderId": order_id, "executedQty": "0", "cummulativeQuoteQty": "0"}

            def get_order(self, _client_id):
                raise BinanceAPIError(400, {"code": -2013})

            def account(self):
                return {}

            def free_balance(self, _account, _asset):
                return Decimal("0.001")

            def ticker_price(self):
                return Decimal("110000")

            def market_sell(self, *_args):
                self.sell_attempts += 1
                raise requests.Timeout("ambiguous response")

        position = {
            "qty": 0.001, "quoteCost": 100, "entry_fee_quote": 0,
            "oco_list_id": 1, "oco_client_id": "oco-test", "oco_order_ids": [10, 11],
        }
        state = {"daily_pnl": 0.0, "position": position}
        api = Api()
        request_ai_exit(api, self.con, state, 789, "AI requested exit")
        recover_ai_exit(api, self.con, state, api.rules)

        self.assertEqual(api.sell_attempts, 1)
        self.assertTrue(state["halted"])
        self.assertTrue(state["pending_ai_exit"]["review_required"])

    def test_autonomous_plan_and_candle_pattern_summary(self):
        rows = [[index, 100, 101, 99, 100, 10] for index in range(20)]
        plan = autonomous_entry_plan({"trading_date": "2026-12-12"}, rows)
        self.assertIsNotNone(plan)
        self.assertAlmostEqual(plan["reward_distance"] / plan["risk_distance"], 2.0)

        engulfing = [
            [0, 102, 103, 99, 100, 10],
            [1, 99, 104, 98, 103, 12],
        ]
        self.assertIn("BULLISH_ENGULFING", candle_pattern_summary(engulfing)["patterns"])

    def test_selected_blue_midline_strategy_fetches_only_closed_one_minute_candles(self):
        class Api:
            def __init__(self):
                self.calls = []

            def klines(self, interval, limit):
                self.calls.append((interval, limit))
                return [[1, 100, 101, 99, 100, 10], [2, 101, 102, 100, 101, 12]]

        api = Api()
        candles = fetch_closed_candles(api)

        self.assertEqual(set(candles), {"1m"})
        self.assertEqual(api.calls, [("1m", 50)])
        self.assertEqual(candles["1m"], [[1, 100, 101, 99, 100, 10]])


if __name__ == "__main__":
    unittest.main()
