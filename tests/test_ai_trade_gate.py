import os
import unittest
from unittest.mock import Mock, patch

from ai_trade_gate import OpenAICompatibleTradeGate


class OpenAICompatibleTradeGateTests(unittest.TestCase):
    def setUp(self):
        self.gate = OpenAICompatibleTradeGate(
            "secret", "test-model", "https://example.test/v1"
        )

    def test_sends_multi_timeframe_context_and_trade_memory(self):
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": '{"decision":"BUY","reason":"Setup confirmed"}'}}]
        }
        self.gate.session.post = Mock(return_value=response)

        result = self.gate.decide(
            {"candlesticks": {"5m": [[1, 100, 102, 99, 101, 20]]}},
            [{"net_pnl": 2.5}],
        )

        self.assertEqual(result, {"decision": "BUY", "reason": "Setup confirmed"})
        args, kwargs = self.gate.session.post.call_args
        self.assertEqual(args[0], "https://example.test/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer secret")
        prompt = kwargs["json"]["messages"][1]["content"]
        self.assertIn('"recent_completed_trades":[{"net_pnl":2.5}]', prompt)
        self.assertIn('"candlesticks"', prompt)

    def test_accepts_sell_decision(self):
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": '{"decision":"SELL","reason":"Exit"}'}}]
        }
        self.gate.session.post = Mock(return_value=response)

        self.assertEqual(self.gate.decide({}, [])["decision"], "SELL")

    def test_rejects_unsupported_decision(self):
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": '{"decision":"SHORT","reason":"No"}'}}]
        }
        self.gate.session.post = Mock(return_value=response)

        with self.assertRaisesRegex(ValueError, "Resposta da IA inválida"):
            self.gate.decide({}, [])

    def test_rejects_non_https_api_url(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            OpenAICompatibleTradeGate("secret", "model", "http://example.test/v1")

    def test_uses_default_openai_model_when_model_is_not_set(self):
        with patch.dict(os.environ, {"AI_API_KEY": "test-key"}, clear=True):
            gate = OpenAICompatibleTradeGate.from_env()
        self.assertEqual(gate.model, "gpt-4o-mini")


if __name__ == "__main__":
    unittest.main()
