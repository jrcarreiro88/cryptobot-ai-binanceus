"""BTC day trader. Safe-by-default paper worker; never submits live orders."""
import json, logging, os, signal, sqlite3, time
from datetime import datetime, timezone
from pathlib import Path
import ccxt
from daytrader_strategy import analyze
from dashboard import start_dashboard

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log=logging.getLogger("btc-daytrader")
SYMBOL="BTC/USD"
DB=Path(os.getenv("DB_PATH","/data/daytrader.sqlite3"))
ORDER_CAP=10.0
EXPOSURE_CAP=20.0
FEE_RATE=0.001
POLL=max(10,int(os.getenv("POLL_SECONDS","30")))
running=True

def stop(*_):
    global running
    running=False
for sig in (signal.SIGTERM,signal.SIGINT):
    signal.signal(sig,stop)

def db():
    DB.parent.mkdir(parents=True,exist_ok=True)
    con=sqlite3.connect(DB,timeout=20)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS bot_state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL)")
    con.execute("INSERT OR IGNORE INTO bot_state(id,payload) VALUES(1,?)",(json.dumps({"cash":20.0,"position":None,"last_bar":0,"daily_pnl":0.0,"day":""}),))
    con.commit()
    return con

def main():
    if os.getenv("DRY_RUN","true").strip().lower() not in ("true","1","yes","on"):
        raise RuntimeError("LIVE BLOCKED: este build ainda é paper-only; DRY_RUN precisa permanecer true.")
    if os.getenv("SYMBOL","BTC/USD") != SYMBOL:
        raise RuntimeError("Este worker opera somente BTC/USD.")
    exchange=ccxt.binanceus({"enableRateLimit":True,"timeout":20000})
    exchange.load_markets()
    if SYMBOL not in exchange.markets:
        raise RuntimeError("BTC/USD indisponível no mercado Binance.US desta conta/região.")
    con=db()
    dashboard=start_dashboard(con,exchange)
    log.info("Read-only dashboard listening on port %s",os.getenv("PORT","8080"))
    log.info("BTC DAYTRADER online | paper_only=true | symbol=%s | order_cap=$%.2f | exposure_cap=$%.2f | db=%s",SYMBOL,ORDER_CAP,EXPOSURE_CAP,DB)
    while running:
        try:
            # Exclude the currently forming candle in both timeframes.
            raw5=exchange.fetch_ohlcv(SYMBOL,"5m",limit=120)
            raw15=exchange.fetch_ohlcv(SYMBOL,"15m",limit=120)
            closed5=raw5[:-1]; closed15=raw15[:-1]
            if len(closed5)<60 or len(closed15)<60:
                log.warning("Insufficient closed candles; waiting.")
                time.sleep(POLL); continue
            signal_data=analyze(closed5,closed15)
            bar=int(closed5[-1][0])
            state=json.loads(con.execute("SELECT payload FROM bot_state WHERE id=1").fetchone()[0])
            now=datetime.now(timezone.utc)
            day=now.date().isoformat()
            if state.get("day")!=day:
                state["day"]=day; state["daily_pnl"]=0.0
            price=float(closed5[-1][4])
            pos=state.get("position")
            action="HOLD"
            if pos:
                stop_price=float(pos["stop"])
                target=float(pos["target"])
                # Closed-bar OHLC exits; if stop and target are both touched, assume stop first.
                candle_low=float(closed5[-1][3]); candle_high=float(closed5[-1][2])
                if candle_low<=stop_price:
                    exit_price=min(price,stop_price)
                    exit_reason="stop"
                elif candle_high>=target:
                    exit_price=target
                    exit_reason="net_target"
                else:
                    exit_price=None
                if exit_price is not None:
                    gross=(exit_price-float(pos["entry"]))*float(pos["qty"])
                    fees=(float(pos["entry"])+exit_price)*float(pos["qty"])*FEE_RATE
                    slippage=(float(pos["entry"])+exit_price)*float(pos["qty"])*0.0015
                    pnl=gross-fees-slippage
                    state["cash"]+=float(pos["qty"])*exit_price*(1-FEE_RATE-0.0015)
                    state["daily_pnl"]+=pnl
                    con.execute("INSERT INTO events(ts,kind,payload) VALUES(?,?,?)",(now.isoformat(),"PAPER_SELL",json.dumps({"price":exit_price,"qty":pos["qty"],"net_pnl":pnl,"reason":exit_reason})))
                    state["position"]=None; action="PAPER_SELL"
            elif signal_data["signal"]=="BUY" and bar>int(state.get("last_bar",0)) and state["daily_pnl"]>-5.0:
                notional=min(ORDER_CAP,EXPOSURE_CAP,float(state["cash"]))
                if notional>=1.0:
                    qty=(notional*(1-FEE_RATE))/price
                    atr_value=float(signal_data["atr14"])
                    state["cash"]-=notional
                    state["position"]={"entry":price,"qty":qty,"cost":notional,"stop":price-1.5*atr_value,"target":price*1.02}
                    con.execute("INSERT INTO events(ts,kind,payload) VALUES(?,?,?)",(now.isoformat(),"PAPER_BUY",json.dumps({"price":price,"qty":qty,"notional":notional,"stop":price-1.5*atr_value,"target":price*1.02})))
                    action="PAPER_BUY"
            state["last_bar"]=bar
            con.execute("UPDATE bot_state SET payload=? WHERE id=1",(json.dumps(state),))
            con.commit()
            con.execute("INSERT INTO events(ts,kind,payload) VALUES(?,?,?)",(now.isoformat(),"ANALYSIS",json.dumps({"signal":signal_data["signal"],"action":action,"details":signal_data})))
            con.commit()
            log.info("BTC/USD signal=%s action=%s price=%.2f reason=%s",signal_data["signal"],action,price,signal_data["reason"])
        except Exception:
            log.exception("Cycle failed; no live order path exists.")
        time.sleep(POLL)
    dashboard.shutdown()
    con.close()

if __name__=="__main__":
    main()
