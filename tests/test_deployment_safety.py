import unittest
from pathlib import Path


class DeploymentSafetyDefaultsTests(unittest.TestCase):
    def test_container_defaults_do_not_enable_real_trading(self):
        dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
        self.assertIn("LIVE_TRADING_ENABLED=false", dockerfile)
        self.assertIn("LIVE_STRATEGY_ENABLED=false", dockerfile)
        self.assertIn("AI_TRADE_GATE_ENABLED=false", dockerfile)


if __name__ == "__main__":
    unittest.main()
