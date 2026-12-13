"""Read-only, token-protected dashboard for BTC Day Trader."""
import json
import os
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlparse


HTML = r"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#0b1020"><title>BTC Brain AI | Painel</title>
<style>
:root{color-scheme:dark;--bg:#0b1020;--line:#26334d;--muted:#8fa1bd;--text:#edf3ff;--green:#35d39a;--red:#ff6d7a;--amber:#ffc66d}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at top,#14213c,var(--bg) 55%);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;color:var(--text)}
main{max-width:1180px;margin:auto;padding:24px 18px 60px}.top{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:22px}
h1{font-size:25px;margin:0}.sub,.muted{color:var(--muted)}.status{display:flex;align-items:center;gap:8px;color:var(--green);font-size:13px}
.dot{width:8px;height:8px;border-radius:50%;background:var(--green);box-shadow:0 0 14px var(--green)}
.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:16px 0}
.card{background:linear-gradient(145deg,#17233b,#11192b);border:1px solid var(--line);border-radius:15px;padding:16px;min-width:0}
.k{font-size:12px;color:var(--muted);margin-bottom:8px}.v{font-size:24px;font-weight:700;letter-spacing:-.5px;overflow-wrap:anywhere}.small{font-size:12px;color:var(--muted);margin-top:5px}
.section{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:25px 0 10px}h2{font-size:17px;margin:0}
.pill{display:inline-flex;border:1px solid var(--line);border-radius:999px;padding:4px 9px;font-size:12px;color:var(--muted)}
.green{color:var(--green)}.red{color:var(--red)}.amber{color:var(--amber)}
.two{display:grid;grid-template-columns:1fr 1fr;gap:12px}.pos{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
@media(max-width:850px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.two{grid-template-columns:1fr}}
@media(max-width:470px){main{padding:17px 12px 40px}.grid{gap:8px}.card{padding:13px}.v{font-size:20px}.pos{grid-template-columns:1fr 1fr}}
.chart-shell{height:620px;width:100%;overflow:hidden;border-radius:12px;background:#0b1020}
.chart-shell .tradingview-widget-container{height:100%;width:100%}
.chart-shell .tradingview-widget-container__widget{height:calc(100% - 28px);width:100%}
@media(max-width:650px){.chart-shell{height:460px}}
</style></head><body>
<main>
<div class="top"><div><h1>BTC Brain AI</h1><div class="sub">Monitoramento público · Binance.US · BTC/USD · Somente leitura</div></div><div><div class="status"><span class="dot"></span><span id="connection">Conectando…</span></div><div class="small" id="updated">—</div></div></div>
<div class="grid">
<div class="card"><div class="k">Preço BTC/USD</div><div class="v" id="price">—</div><div class="small">Cotação pública</div></div>
<div class="card"><div class="k">Modo do robô</div><div class="v" id="mode">—</div><div class="small">Conexão operacional</div></div>
<div class="card"><div class="k">Estado do serviço</div><div class="v" id="runtime">—</div><div class="small">Monitoramento automático</div></div>
<div class="card"><div class="k">Sinal operacional</div><div class="v" id="signal">—</div><div class="small" id="signal_reason">Aguardando análise.</div></div>
</div>
<div class="section"><h2>Estado e segurança</h2><span class="pill">Painel público · somente leitura</span></div>
<div class="card"><div id="safety" class="muted">—</div><hr style="border-color:var(--line);margin:14px 0"><div class="k">Último ciclo de análise</div><div id="diagnostics" style="overflow-wrap:anywhere">—</div></div>
<div class="section"><h2>TradingView · BTC ao vivo</h2><span class="pill">BINANCE.US · BTC/USDT · 1h</span></div>
<div class="card chart-shell">
  <div class="tradingview-widget-container">
    <div class="tradingview-widget-container__widget"></div>
    <div class="tradingview-widget-copyright"><a href="https://www.tradingview.com/symbols/BTCUSDT/?exchange=BINANCEUS" rel="noopener nofollow" target="_blank"><span>BTC/USDT chart</span></a> · <span>TradingView</span></div>
    <script type="text/javascript" src="https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js" async>
    {
      "autosize": true,
      "symbol": "BINANCEUS:BTCUSDT",
      "interval": "60",
      "timezone": "America/New_York",
      "theme": "dark",
      "style": "1",
      "locale": "br",
      "allow_symbol_change": true,
      "calendar": false,
      "details": true,
      "hotlist": false,
      "hide_side_toolbar": false,
      "hide_top_toolbar": false,
      "hide_legend": false,
      "hide_volume": false,
      "save_image": true,
      "withdateranges": true,
      "support_host": "https://www.tradingview.com"
    }
    </script>
  </div>
</div>
<div class="section"><h2>Diagnóstico da estratégia operacional</h2><span class="pill" id="score">—</span></div>
<div class="card"><div id="strategy_reason" class="muted">Aguardando análise.</div><div id="strategy_checks" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;margin-top:14px"></div><div class="small" id="method_notes" style="margin-top:12px"></div></div>
<div class="section"><h2>BTC Brain AI · Pine Script · 1 hora</h2><span class="pill" id="brain_signal">Aguardando candles</span></div>
<div class="card">
  <div class="pos">
    <div><div class="k">EMA rápida</div><div class="v" id="brain_ema_fast">—</div></div>
    <div><div class="k">EMA lenta</div><div class="v" id="brain_ema_slow">—</div></div>
    <div><div class="k">EMA tendência</div><div class="v" id="brain_ema_trend">—</div></div>
    <div><div class="k">RSI 14</div><div class="v" id="brain_rsi">—</div></div>
    <div><div class="k">Volume / média</div><div class="v" id="brain_volume_ratio">—</div></div>
    <div><div class="k">Fechamento BTC/USD</div><div class="v" id="brain_close">—</div></div>
  </div>
  <div class="small" id="brain_reason">Aguardando 201 candles horários fechados.</div>
  <div class="small">Este painel não envia ordens e não exibe saldos, posições ou histórico privado da conta.</div>
</div>
<div class="section"><h2>Pine Script · BTC Spot 1 minuto · Linha Azul (15 candles)</h2><span class="pill" id="pine_signal">Aguardando candles</span></div>
<div class="card">
  <div class="pos">
    <div><div class="k">EMA 9</div><div class="v" id="pine_ema_fast">—</div></div>
    <div><div class="k">EMA 21</div><div class="v" id="pine_ema_slow">—</div></div>
    <div><div class="k">ATR 14</div><div class="v" id="pine_atr">—</div></div>
    <div><div class="k">Linha Azul · meio 15m</div><div class="v" id="pine_midline">—</div></div>
    <div><div class="k">Máxima da faixa</div><div class="v" id="pine_range_high">—</div></div>
    <div><div class="k">Mínima da faixa</div><div class="v" id="pine_range_low">—</div></div>
    <div><div class="k">RSI 14</div><div class="v" id="pine_rsi">—</div></div>
    <div><div class="k">Volume / SMA20</div><div class="v" id="pine_volume_ratio">—</div></div>
    <div><div class="k">Stop Loss · 0,5 ATR</div><div class="v" id="pine_stop">—</div></div>
    <div><div class="k">Take Profit · 1,0 ATR</div><div class="v" id="pine_target">—</div></div>
    <div><div class="k">Stop breakeven · 50% do alvo</div><div class="v" id="pine_trail">—</div></div>
  </div>
  <div class="small" id="pine_reason">Aguardando 22 candles de 1 minuto fechados.</div>
  <div class="small">Compra somente com cruzamento altista EMA 9/21 ou cruzamento do preço acima da Linha Azul (meio da máxima/mínima dos últimos 15 candles de 1m), RSI 50–70 e volume > SMA20 × 1,2. SL 0,5 ATR, TP 1,0 ATR, stop movido para entrada quando a máxima atingir 50% do alvo e venda no fechamento abaixo da Linha Azul. Capital de referência US$ 20; tamanho 95% do patrimônio; comissão de backtest 0,02%. Execução real depende de LIVE_STRATEGY_ENABLED.</div>
</div>
<div class="section"><h2>Estratégia anterior recuperada · Fair Pricing · 1 minuto</h2><span class="pill" id="fair_signal">Aguardando candles</span></div>
<div class="card">
  <div class="pos">
    <div><div class="k">Viés 6h / 12h</div><div class="v" id="fair_bias">—</div></div>
    <div><div class="k">Setup</div><div class="v" id="fair_setup">—</div></div>
    <div><div class="k">Fair price</div><div class="v" id="fair_price">—</div></div>
    <div><div class="k">Risco / retorno</div><div class="v" id="fair_rr">—</div></div>
    <div><div class="k">Stop</div><div class="v" id="fair_stop">—</div></div>
    <div><div class="k">Alvo</div><div class="v" id="fair_target">—</div></div>
  </div>
  <div class="small" id="fair_reason">Aguardando 722 candles de 1 minuto fechados (12h de histórico).</div>
  <div class="small">Fair Pricing é a estratégia anterior: avalia cada candle de 1 minuto nas janelas de sessão definidas. Modo SHADOW; nenhuma ordem é enviada.</div>
</div>
<div class="small" style="text-align:center;margin-top:20px">Atualização automática · 5 segundos</div>
</main>
<script>
const $=id=>document.getElementById(id);
const money=n=>n==null?"—":Number(n).toLocaleString("en-US",{style:"currency",currency:"USD"});
const set=(id,value)=>$(id).textContent=value??"—";
async function load(){
 try{
  const r=await fetch("/api/dashboard",{cache:"no-store"});
  if(!r.ok)throw new Error("HTTP "+r.status);
  const d=await r.json();
  set("connection","Conectado");set("updated","Atualizado "+new Date(d.updated_at).toLocaleTimeString());
  set("price",money(d.price));set("mode",d.mode==="LIVE"?"REAL":"PAPER");
  $("mode").className="v "+(d.mode==="LIVE"?"amber":"green");
  set("runtime",d.runtime);
  set("signal",d.last_signal||"HOLD");
  $("signal").className="v "+(d.last_signal==="BUY"?"green":(d.last_signal==="SELL"||d.last_signal==="SHORT")?"red":"amber");
  set("signal_reason",d.strategy_reason||"Aguardando análise operacional.");
  set("safety",(d.safety||[]).join(" · "));
  const cycle=d.last_cycle_at?new Date(d.last_cycle_at).toLocaleString():"Nenhum ciclo concluído registrado";
  set("diagnostics",cycle);
  const checks=d.strategy_diagnostics||{};
  const labels={daily_sma50:"SMA50 diária (regime de risco)",market_structure:"Estrutura 15m",liquidity_sweep:"Liquidity Sweep",poc:"POC estimado",vwap:"VWAP",order_block:"Order Block estimado",bullish_reversal_5m:"Reversão 5m"};
  const box=$("strategy_checks");box.innerHTML="";
  for(const [key,label] of Object.entries(labels)){const item=checks[key]||{};const ok=item.confirmed===true;const status=item.status||"UNAVAILABLE";const el=document.createElement("div");el.className="card";el.style.padding="11px";const title=document.createElement("div");title.textContent=label;title.className="k";const val=document.createElement("div");val.textContent=status;val.className=ok?"green":(status==="UNAVAILABLE"?"muted":"amber");val.style.fontWeight="700";const extra=document.createElement("div");extra.className="small";extra.textContent=item.method||item.role||"";el.append(title,val,extra);box.appendChild(el)}
  set("score",(d.confluence_score??"—")+"/"+(d.required_confluences??"—")+" grupos");
  set("strategy_reason",d.strategy_reason||"Sem diagnóstico registrado.");
  set("method_notes","POC: estimativa por OHLCV. Order Block: zona mecânica por candles; não representa fluxo institucional.");
  const brain=d.btc_brain||{};
  const brainSignal=brain.signal||"Aguardando candles";
  set("brain_signal",brainSignal);
  $("brain_signal").className="pill "+(brainSignal==="BUY"?"green":brainSignal==="SELL"?"red":"amber");
  set("brain_ema_fast",brain.ema_fast==null?"—":Number(brain.ema_fast).toFixed(2));
  set("brain_ema_slow",brain.ema_slow==null?"—":Number(brain.ema_slow).toFixed(2));
  set("brain_ema_trend",brain.ema_trend==null?"—":Number(brain.ema_trend).toFixed(2));
  set("brain_rsi",brain.rsi==null?"—":Number(brain.rsi).toFixed(2));
  set("brain_volume_ratio",brain.volume_ratio==null?"—":Number(brain.volume_ratio).toFixed(2)+"x");
  set("brain_close",brain.close==null?"—":money(brain.close));
  set("brain_reason",brain.reason||"Aguardando candles horários fechados da Binance.US.");

  const pine=d.pine_scalping_candidate||{};
  const pineSignal=pine.signal||"Aguardando candles";
  set("pine_signal",pineSignal);
  $("pine_signal").className="pill "+(pineSignal==="BUY"?"green":pineSignal==="SELL"?"red":"amber");
  set("pine_ema_fast",pine.ema_fast==null?"—":Number(pine.ema_fast).toFixed(2));
  set("pine_ema_slow",pine.ema_slow==null?"—":Number(pine.ema_slow).toFixed(2));
  set("pine_atr",pine.atr==null?"—":money(pine.atr));
  set("pine_midline",pine.mid_line==null?"—":money(pine.mid_line));
  set("pine_range_high",pine.range_high==null?"—":money(pine.range_high));
  set("pine_range_low",pine.range_low==null?"—":money(pine.range_low));
  set("pine_rsi",pine.rsi==null?"—":Number(pine.rsi).toFixed(2));
  set("pine_volume_ratio",pine.volume_ratio==null?"—":Number(pine.volume_ratio).toFixed(2)+"x");
  const plan=pine.plan||{};
  set("pine_stop",plan.initial_stop==null?"—":money(plan.initial_stop));
  set("pine_target",plan.take_profit==null?"—":money(plan.take_profit));
  set("pine_trail",plan.breakeven_trigger_price==null?"—":money(plan.breakeven_trigger_price));
  set("pine_reason",pine.reason||"Aguardando 22 candles de 1 minuto fechados.");

  const fair=d.fair_pricing_candidate||{};
  const fairSignal=fair.signal||"Aguardando candles";
  set("fair_signal",fairSignal);
  $("fair_signal").className="pill "+(fairSignal==="BUY"?"green":fairSignal==="SELL"||fairSignal==="SHORT"?"red":"amber");
  set("fair_bias",fair.bias||"—");
  set("fair_setup",fair.setup_type||"—");
  set("fair_price",fair.fair_price==null?"—":money(fair.fair_price));
  set("fair_rr",fair.reward_risk==null?"—":Number(fair.reward_risk).toFixed(2)+"R");
  set("fair_stop",fair.stop_price==null?"—":money(fair.stop_price));
  set("fair_target",fair.target_price==null?"—":money(fair.target_price));
  set("fair_reason",fair.reason||"Aguardando 722 candles de 1 minuto fechados (12h de histórico).");
 }catch(e){set("connection","Sem conexão");set("updated",e.message)}
}
load();
setInterval(load,5000);
</script></body></html>"""


def _read_state(con, table):
    try:
        row = con.execute("SELECT payload FROM " + table + " WHERE id=1").fetchone()
        return json.loads(row[0]) if row else {}
    except sqlite3.Error:
        return {}


def _event_rows(con, table, limit):
    try:
        rows = con.execute(
            "SELECT ts,kind,payload FROM " + table + " ORDER BY id DESC LIMIT ?",
            (limit,)
        ).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for ts, kind, raw in rows:
        try:
            p = json.loads(raw)
        except (TypeError, ValueError):
            p = {}
        out.append({"ts": ts, "kind": kind, "payload": p})
    return out



def dashboard_snapshot(con, exchange=None, live_mode=False):
    """Return public-safe market and strategy status; never expose account data."""
    live = _read_state(con, "live_state")
    paper = _read_state(con, "bot_state")
    state = live if live_mode else paper

    price = None
    if exchange is not None:
        try:
            price = float(exchange.fetch_ticker("BTC/USD")["last"])
        except Exception:
            pass

    if state.get("setup_required"):
        runtime = "Aguardando configuração"
    elif state.get("halted"):
        runtime = "Pausado por segurança"
    else:
        runtime = "Ativo"

    safety = [
        "Painel público somente leitura",
        "Nenhum saldo, posição ou histórico financeiro é exibido",
        "O painel não envia ordens",
        "BTC Brain AI: análise horária; execução separada",
        "Pine 1m Spot Linha Azul: execução controlada por LIVE_STRATEGY_ENABLED",
        "Fair Pricing 1m recuperada: comparação shadow com Pine; não envia ordens",
    ]
    if live_mode:
        safety.append("Serviço conectado ao modo REAL da Binance.US")
        if os.getenv("LIVE_STRATEGY_ENABLED", "false").lower() not in ("true", "1", "yes", "on"):
            safety.append("Ordens reais bloqueadas pela configuração da estratégia")
        elif state.get("halted"):
            safety.append("Execução suspensa por um bloqueio de segurança")
        else:
            safety.append("Estratégia operacional habilitada; ordens dependem de sinal e limites de risco")
    else:
        safety.append("Modo PAPER: nenhuma ordem real")

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "LIVE" if live_mode else "PAPER",
        "runtime": runtime,
        "last_cycle_at": state.get("last_cycle_at"),
        "last_signal": state.get("last_signal", "HOLD"),
        "strategy_diagnostics": state.get("strategy_diagnostics", {}),
        "strategy_reason": state.get("strategy_reason", ""),
        "confluence_score": state.get("confluence_score"),
        "required_confluences": state.get("required_confluences"),
        "btc_brain": state.get("btc_brain"),
        "pine_scalping_candidate": state.get("pine_scalping_candidate"),
        "fair_pricing_candidate": state.get("fair_pricing_candidate"),
        "price": price,
        "safety": safety,
    }


def make_handler(database_path, exchange, live_mode):
    """Build an HTTP handler that opens a fresh SQLite connection per request.

    SQLite connections are thread-bound by default. The trading worker and the
    ThreadingHTTPServer must therefore never share the worker's connection.
    """
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/health":
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/" or path == "/index.html":
                body = HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if path != "/api/dashboard":
                self.send_error(404)
                return
            if database_path:
                request_connection = sqlite3.connect(database_path, timeout=10)
                try:
                    request_connection.execute("PRAGMA query_only = ON")
                    snapshot = dashboard_snapshot(request_connection, exchange, live_mode)
                finally:
                    request_connection.close()
            else:
                # In-memory databases have no filesystem path. This fallback is
                # useful in single-threaded tests; production always uses DB_PATH.
                snapshot = {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "mode": "LIVE" if live_mode else "PAPER",
                    "runtime": "Indisponível",
                    "last_cycle_at": None,
                    "last_signal": "HOLD",
                    "strategy_diagnostics": {},
                    "strategy_reason": "Banco de dados não possui caminho de arquivo.",
                    "confluence_score": None,
                    "required_confluences": None,
                    "btc_brain": None,
                    "price": None,
                    "safety": ["Painel público somente leitura", "Leitura do banco indisponível"],
                }
            data = json.dumps(
                snapshot, separators=(",", ":"), default=str
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

    return Handler


def start_dashboard(connection, exchange):
    live_mode = (
        os.getenv("DRY_RUN", "true").strip().lower() not in ("true", "1", "yes", "on")
        and os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")
    )
    database_path = os.getenv("DB_PATH", "").strip()
    if not database_path:
        try:
            database_rows = connection.execute("PRAGMA database_list").fetchall()
            database_path = next(
                (row[2] for row in database_rows if row[1] == "main" and row[2]),
                "",
            )
        except sqlite3.Error:
            database_path = ""
    port = int(os.getenv("PORT", "8080"))
    server = ThreadingHTTPServer(
        ("0.0.0.0", port), make_handler(database_path, exchange, live_mode)
    )
    server.daemon_threads = True
    Thread(target=server.serve_forever, name="dashboard", daemon=True).start()
    return server
