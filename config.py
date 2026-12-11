import os
import math


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be an explicit boolean (true/false); got {raw!r}")


SYMBOL = os.getenv("SYMBOL", "BTC/USD")
TIMEFRAME = "1d"
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "30"))
S1_LONG_TRIGGER_USD = float(os.getenv("S1_LONG_TRIGGER_USD", "45539"))
if not math.isfinite(S1_LONG_TRIGGER_USD) or S1_LONG_TRIGGER_USD <= 0:
    raise ValueError("S1_LONG_TRIGGER_USD must be positive and finite")
DRY_RUN = env_bool("DRY_RUN", True)
API_KEY = os.getenv("BINANCEUS_API_KEY", "")
API_SECRET = os.getenv("BINANCEUS_API_SECRET", "")
DB_PATH = os.getenv("DB_PATH", "/data/turtle.sqlite3")
RISK_PER_UNIT = float(os.getenv("RISK_PER_UNIT", "0.01"))
MAX_ORDER_USD = float(os.getenv("MAX_ORDER_USD", "5"))
MAX_POSITION_USD = float(os.getenv("MAX_POSITION_USD", "25"))
MAX_UNITS = int(os.getenv("MAX_UNITS", "4"))
FEE_BUFFER = float(os.getenv("FEE_BUFFER", "0.003"))
MIN_QUOTE_RESERVE = float(os.getenv("MIN_QUOTE_RESERVE", "1"))
ALLOW_EMPTY_STATE = env_bool("ALLOW_EMPTY_STATE", False)
VERIFY_ACCOUNT_READS = env_bool("VERIFY_ACCOUNT_READS", False)
VERIFY_TRADE_PERMISSIONS = env_bool("VERIFY_TRADE_PERMISSIONS", False)

DAILY_LOSS_LIMIT_USD = float(os.getenv("DAILY_LOSS_LIMIT_USD", "10"))
