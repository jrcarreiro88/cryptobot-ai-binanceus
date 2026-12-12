"""Research-only BTC strategy tournament. Public klines only; never places orders."""
from __future__ import annotations

import argparse
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE = "https://api.binance.us"
STEP_MS = 15 * 60 * 1000
FEE = 0.0002
SLIPPAGE = 0.0005
MAX_NOTIONAL = 15.0
MAX_RISK = 0.50


def fetch_klines(symbol: str, days: int) -> list[list[float]]:
    end = int(time.time() * 1000)
    start = end - days * 86_400_000
    rows: dict[int, list[float]] = {}
    cursor = start
    with requests.Session() as s:
        s.headers["User-Agent"] = "CryptoBot-Strategy-Tournament/1.0"
        while cursor < end:
            r = s.get(f"{BASE}/api/v3/klines", params={
                "symbol": symbol, "interval": "15m", "startTime": cursor,
                "endTime": end, "limit": 1000}, timeout=30)
            r.raise_for_status()
            batch = r.json()
            if not batch:
                break
            for x in batch:
                # Keep only candles that have fully closed by the fetch timestamp.
                if int(x[6]) < end:
                    rows[int(x[0])] = [float(x[i]) for i in (0, 1, 2, 3, 4, 5, 6)]
            nxt = int(batch[-1][0]) + STEP_MS
            if nxt <= cursor:
                raise RuntimeError("Kline pagination failed to advance")
            cursor = nxt
            if len(batch) < 1000:
                break
            time.sleep(0.08)
    data = [rows[k] for k in sorted(rows)]
    if len(data) < 5000:
        raise RuntimeError(f"Insufficient data for {symbol}: {len(data)} candles")
    gap_after = [i for i, (a, b) in enumerate(zip(data, data[1:])) if b[0] - a[0] != STEP_MS]
    gap_report = [{"after_utc": datetime.fromtimestamp(data[i][0] / 1000, timezone.utc).isoformat(),
                   "before_utc": datetime.fromtimestamp(data[i + 1][0] / 1000, timezone.utc).isoformat(),
                   "missing_intervals": int((data[i + 1][0] - data[i][0]) / STEP_MS) - 1}
                  for i in gap_after]
    return data, gap_after, gap_report


def sma(x: list[float], n: int) -> list[float]:
    out = [math.nan] * len(x)
    total = 0.0
    for i, v in enumerate(x):
        total += v
        if i >= n:
            total -= x[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def ema(x: list[float], n: int) -> list[float]:
    out = [math.nan] * len(x)
    alpha = 2.0 / (n + 1)
    value = math.nan
    for i, v in enumerate(x):
        value = v if math.isnan(value) else alpha * v + (1 - alpha) * value
        if i >= n - 1:
            out[i] = value
    return out


def rsi(x: list[float], n: int = 14) -> list[float]:
    out = [math.nan] * len(x)
    gains = [0.0] * len(x)
    losses = [0.0] * len(x)
    for i in range(1, len(x)):
        d = x[i] - x[i - 1]
        gains[i] = max(d, 0.0)
        losses[i] = max(-d, 0.0)
    ag = sum(gains[1:n + 1]) / n
    al = sum(losses[1:n + 1]) / n
    for i in range(n, len(x)):
        if i > n:
            ag = (ag * (n - 1) + gains[i]) / n
            al = (al * (n - 1) + losses[i]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr(data: list[list[float]], n: int = 14) -> list[float]:
    tr = [math.nan] * len(data)
    for i in range(1, len(data)):
        _, _, h, l, c, _, _ = data[i]
        pc = data[i - 1][4]
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
    out = [math.nan] * len(data)
    if len(data) > n:
        v = sum(tr[1:n + 1]) / n
        out[n] = v
        for i in range(n + 1, len(data)):
            v = (v * (n - 1) + tr[i]) / n
            out[i] = v
    return out


def rolling_extreme(x: list[float], n: int, high: bool = True) -> list[float]:
    out = [math.nan] * len(x)
    for i in range(n, len(x)):
        w = x[i - n:i]  # strictly prior candles; no current-bar lookahead
        out[i] = max(w) if high else min(w)
    return out


def indicators(data: list[list[float]]) -> dict[str, list[float]]:
    close = [x[4] for x in data]
    high = [x[2] for x in data]
    low = [x[3] for x in data]
    vol = [x[5] for x in data]
    mid = sma(close, 20)
    sd = [math.nan] * len(data)
    for i in range(19, len(data)):
        m = mid[i]
        sd[i] = math.sqrt(sum((v - m) ** 2 for v in close[i - 19:i + 1]) / 20)
    # UTC-day VWAP uses only candles from the same UTC day up to the current close.
    vwap = [math.nan] * len(data)
    pv = vv = 0.0
    day = None
    for i, row in enumerate(data):
        d = int(row[0] // 86_400_000)
        if d != day:
            day, pv, vv = d, 0.0, 0.0
        typical = (row[2] + row[3] + row[4]) / 3
        pv += typical * row[5]
        vv += row[5]
        vwap[i] = pv / vv if vv else row[4]
    return {
        "close": close, "high": high, "low": low, "volume": vol,
        "ema20": ema(close, 20), "ema50": ema(close, 50),
        "ema100": ema(close, 100), "ema200": ema(close, 200),
        "rsi": rsi(close), "atr": atr(data), "mid": mid, "sd": sd,
        "upper": [mid[i] + 2 * sd[i] if not math.isnan(sd[i]) else math.nan for i in range(len(data))],
        "lower": [mid[i] - 2 * sd[i] if not math.isnan(sd[i]) else math.nan for i in range(len(data))],
        "prior_high48": rolling_extreme(high, 48),
        "prior_high96": rolling_extreme(high, 96),
        "prior_low20": rolling_extreme(low, 20),
        "vol_sma20": sma(vol, 20), "vwap": vwap,
    }


def signal(name: str, i: int, z: dict[str, list[float]]) -> bool:
    c, p = z["close"][i], z["close"][i - 1]
    r, rp = z["rsi"][i], z["rsi"][i - 1]
    if any(math.isnan(z[k][i]) for k in ("atr", "ema50", "rsi")):
        return False
    if name == "trend_pullback":
        return c > z["ema200"][i] and z["ema20"][i] > z["ema50"][i] and p <= z["ema20"][i - 1] and c > z["ema20"][i] and 45 <= r <= 68
    if name == "momentum":
        return c > z["prior_high48"][i] and c > z["ema100"][i] and r > 55
    if name == "breakout":
        return c > z["prior_high96"][i] and z["volume"][i] > 1.2 * z["vol_sma20"][i]
    if name == "mean_reversion":
        return c < z["lower"][i] and r < 30 and rp >= 0
    if name == "vwap_reclaim":
        return p <= z["vwap"][i - 1] and c > z["vwap"][i] and c > z["ema50"][i] and z["volume"][i] > z["vol_sma20"][i]
    raise ValueError(name)


def simulate(name: str, data: list[list[float]], z: dict[str, list[float]], start: int, end: int, gap_after: list[int]) -> dict:
    trades = []
    pos = None
    gap_set = set(gap_after)
    blocked_until = 220
    i = max(start, 220)
    while i < end - 1:
        row = data[i]
        # Never hold through a missing-candle boundary. Suppress new entries for
        # 200 bars after a gap so long-lookback indicators can re-stabilize.
        if i in gap_set:
            blocked_until = max(blocked_until, i + 201)
            if pos is not None:
                exit_price = row[4] * (1 - SLIPPAGE)
                units = pos["notional"] / pos["entry"]
                pnl = (exit_price - pos["entry"]) * units - (pos["entry"] + exit_price) * units * FEE
                trades.append({"entry_utc": datetime.fromtimestamp(data[pos["entry_i"]][0] / 1000, timezone.utc).isoformat(),
                               "exit_utc": datetime.fromtimestamp(row[0] / 1000, timezone.utc).isoformat(),
                               "pnl_usd": round(pnl, 6), "reason": "data_gap",
                               "notional_usd": round(pos["notional"], 4)})
                pos = None
        if pos is None:
            if i > blocked_until and signal(name, i, z):
                # Signal is known only after candle i closes; enter at candle i+1 open.
                j = i + 1
                entry_raw = data[j][1]
                stop_dist = 1.5 * z["atr"][i]
                if stop_dist > 0 and math.isfinite(stop_dist):
                    entry = entry_raw * (1 + SLIPPAGE)
                    qty_notional = min(MAX_NOTIONAL, MAX_RISK / (stop_dist / entry))
                    qty_notional = min(qty_notional, 20.0)
                    stop = entry - stop_dist
                    target = entry + 2.25 * stop_dist
                    pos = {"entry_i": j, "entry": entry, "stop": stop, "target": target,
                           "notional": qty_notional, "risk": qty_notional * stop_dist / entry}
                    i = j
                    continue
        else:
            # Conservative intrabar ordering: if stop and target both touched, stop wins.
            h, l, c = row[2], row[3], row[4]
            exit_raw = None
            reason = None
            if l <= pos["stop"]:
                exit_raw, reason = pos["stop"], "stop"
            elif h >= pos["target"]:
                exit_raw, reason = pos["target"], "target"
            elif i - pos["entry_i"] >= 64:
                exit_raw, reason = c, "time"
            elif name == "mean_reversion" and c >= z["mid"][i]:
                exit_raw, reason = c, "mean_revert"
            if exit_raw is not None:
                exit_price = exit_raw * (1 - SLIPPAGE)
                units = pos["notional"] / pos["entry"]
                gross = (exit_price - pos["entry"]) * units
                fees = (pos["entry"] + exit_price) * units * FEE
                pnl = gross - fees
                trades.append({"entry_utc": datetime.fromtimestamp(data[pos["entry_i"]][0] / 1000, timezone.utc).isoformat(),
                               "exit_utc": datetime.fromtimestamp(row[0] / 1000, timezone.utc).isoformat(),
                               "pnl_usd": round(pnl, 6), "reason": reason,
                               "notional_usd": round(pos["notional"], 4)})
                pos = None
        i += 1
    if pos is not None:
        row = data[end - 1]
        exit_price = row[4] * (1 - SLIPPAGE)
        units = pos["notional"] / pos["entry"]
        pnl = (exit_price - pos["entry"]) * units - (pos["entry"] + exit_price) * units * FEE
        trades.append({"entry_utc": datetime.fromtimestamp(data[pos["entry_i"]][0] / 1000, timezone.utc).isoformat(),
                       "exit_utc": datetime.fromtimestamp(row[0] / 1000, timezone.utc).isoformat(),
                       "pnl_usd": round(pnl, 6), "reason": "segment_end",
                       "notional_usd": round(pos["notional"], 4)})
    pnls = [t["pnl_usd"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    equity = peak = max_dd = 0.0
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    gp, gl = sum(wins), abs(sum(losses))
    return {
        "trades": len(trades), "wins": len(wins),
        "win_rate_pct": round(100 * len(wins) / len(trades), 2) if trades else 0.0,
        "net_pnl_usd": round(sum(pnls), 4),
        "profit_factor": round(gp / gl, 3) if gl else (None if not gp else "inf"),
        "max_drawdown_usd": round(max_dd, 4),
        "avg_trade_usd": round(sum(pnls) / len(pnls), 5) if pnls else 0.0,
        "trades_detail": trades,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--days", type=int, default=730)
    ap.add_argument("--out", default="strategy-tournament")
    args = ap.parse_args()
    data, gap_after, gap_report = fetch_klines(args.symbol, args.days)
    z = indicators(data)
    split = int(len(data) * 0.70)
    names = ("trend_pullback", "momentum", "breakout", "mean_reversion", "vwap_reclaim")
    results = {}
    for name in names:
        results[name] = {
            "train": simulate(name, data, z, 220, split, gap_after),
            "out_of_sample": simulate(name, data, z, split, len(data), gap_after),
        }
        # Detailed trade lists remain available in the JSON artifact.
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "symbol": args.symbol, "venue": "Binance.US", "interval": "15m",
        "candles": len(data),
        "data_gaps": gap_report,
        "first_candle_utc": datetime.fromtimestamp(data[0][0] / 1000, timezone.utc).isoformat(),
        "last_candle_utc": datetime.fromtimestamp(data[-1][0] / 1000, timezone.utc).isoformat(),
        "split": {"train_pct": 70, "out_of_sample_pct": 30, "split_candle_utc": datetime.fromtimestamp(data[split][0] / 1000, timezone.utc).isoformat()},
        "assumptions": {"fee_per_side": FEE, "slippage_per_side": SLIPPAGE,
                        "max_order_usd": MAX_NOTIONAL, "max_risk_per_trade_usd": MAX_RISK,
                        "max_exposure_usd": 20, "stop_atr": 1.5, "target_r": 2.25,
                        "max_holding_bars": 64, "same_bar_stop_target": "stop first",
                        "signal": "completed candle; enter next candle open",
                        "data_note": "BTCUSDT is a USDT-quoted proxy, not BTC/USD; no cross-symbol blending. Missing-candle boundaries force exit and suppress new signals for 200 bars."},
        "results": results,
        "interpretation": "Research screen only. OOS is a single holdout, not proof of future edge. Fewer than 100 OOS trades is insufficient for the requested 100-trade confidence screen. No live orders or production changes.",
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "strategy_tournament.json").write_text(json.dumps(report, indent=2))
    compact = {k: {s: {m: v[m] for m in ("trades", "win_rate_pct", "net_pnl_usd", "profit_factor", "max_drawdown_usd", "avg_trade_usd")} for s, v in val.items()} for k, val in results.items()}
    print(json.dumps({"summary": compact, "metadata": {k: report[k] for k in ("symbol", "candles", "first_candle_utc", "last_candle_utc", "split")}}, indent=2))


if __name__ == "__main__":
    main()
