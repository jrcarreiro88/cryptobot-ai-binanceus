"""Read-only status page for the single selected BTC 1m Blue Line Spot strategy."""
import json
import os
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlparse


HTML = r"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#0b1020"><title>BTC 1m Spot Bot</title>
<style>
:root{color-scheme:dark;--bg:#0b1020;--line:#26334d;--muted:#8fa1bd;--text:#edf3ff;--green:#35d39a;--red:#ff6d7a;--amber:#ffc66d}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at top,#14213c,var(--bg) 55%);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;color:var(--text)}
main{max-width:1000px;margin:auto;padding:24px 18px 50px}.top{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;margin-bottom:22px}
h1{font-size:25px;margin:0}h2{font-size:17px;margin:0}.sub,.muted,.small{color:var(--muted)}
.status{display:flex;align-items:center;gap:8px;font-size:13px}.dot{width:8px;height:8px;border-radius:50%;background:var(--green);box-shadow:0 0 14px var(--green)}
.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:16px 0}
.card{background:linear-gradient(145deg,#17233b,#11192b);border:1px solid var(--line);border-radius:15px;padding:16px;min-width:0}
.k{font-size:12px;color:var(--muted);margin-bottom:8px}.v{font-size:23px;font-weight:700;letter-spacing:-.5px;overflow-wrap:anywhere}
.small{font-size:12px;margin-top:6px}.section{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:25px 0 10px}
.pill{display:inline-flex;border:1px solid var(--line);border-radius:999px;padding:4px 9px;font-size:12px;color:var(--muted)}
.green{color:var(--green)}.red{color:var(--red)}.amber{color:var(--amber)}
.metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.note{border-left:3px solid var(--amber);padding:10px 12px;background:#19243a;border-radius:8px}
@media(max-width:750px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:460px){main{padding:16px 11px 35px}.grid{gap:8px}.card{padding:12px}.v{font-size:19px}.metrics{gap:8px}}
</style>
</head>
<body><main>
<div class="top">
  <div><h1>BTC 1m Spot Bot</h1><div class="sub">Binance.US · BTC/USD · Estratégia Linha Azul 15 candles</div></div>
  <div><div class="status"><span class="dot"></span><span id="connection">Conectando…</span></div><div class="small" id="updated">—</div></div>
</div>
<div class="grid">
  <div class="card"><div class="k">Preço BTC/USD</div><div class="v" id="price">—</div></div>
  <div class="card"><div class="k">Modo</div><div class="v" id="mode">—</div><div class="small" id="mode_note">—</div></div>
  <div class="card"><div class="k">Serviço</div><div class="v" id="runtime">—</div></div>
  <div class="card"><div class="k">Sinal</div><div class="v" id="signal">—</div><div class="small" id="reason">Aguardando candle fechado.</div></div>
</div>
<div class="section"><h2>Estratégia selecionada · 1 minuto</h2><span class="pill">Somente LONG Spot</span></div>
<div class="card">
  <div class="metrics">
    <div><div class="k">Linha Azul · meio 15 candles</div><div class="v" id="midline">—</div></div>
    <div><div class="k">Máxima 15 candles</div><div class="v" id="range_high">—</div></div>
    <div><div class="k">Mínima 15 candles</div><div class="v" id="range_low">—</div></div>
    <div><div class="k">EMA 9</div><div class="v" id="ema_fast">—</div></div>
    <div><div class="k">EMA 21</div><div class="v" id="ema_slow">—</div></div>
    <div><div class="k">RSI 14</div><div class="v" id="rsi">—</div></div>
    <div><div class="k">Volume / SMA20</div><div class="v" id="volume_ratio">—</div></div>
    <div><div class="k">ATR 14</div><div class="v" id="atr">—</div></div>
    <div><div class="k">Stop Loss inicial · 0,5 ATR</div><div class="v" id="stop">—</div></div>
    <div><div class="k">Take Profit · 1,0 ATR</div><div class="v" id="target">—</div></div>
    <div><div class="k">Gatilho breakeven · 50% do alvo</div><div class="v" id="breakeven">—</div></div>
    <div><div class="k">Posição / proteção</div><div class="v" id="position">—</div></div>
  </div>
  <div class="small" id="bar_time">Aguardando histórico de candles fechados.</div>
</div>
<div class="section"><h2>Regras do código</h2><span class="pill">Configuração final fornecida</span></div>
<div class="card">
  <div>Entrada: cruzamento de alta EMA 9/21 acima da Linha Azul, ou cruzamento do preço acima da Linha Azul com EMA 9 &gt; EMA 21; RSI entre 50 e 70; volume &gt; SMA20 × 1,2.</div>
  <div class="small">Stop 0,5 ATR · alvo 1,0 ATR · stop movido para entrada ao atingir 50% do alvo · saída pela Linha Azul desativada.</div>
  <div class="small">Capital de referência US$ 20 · posição de 95% · comissão de backtest 0,02%. O robô só avalia candles de 1 minuto fechados; não compra a cada minuto.</div>
</div>
<div class="section"><h2>Segurança e execução</h2></div>
<div class="card"><div id="safety" class="muted">—</div><div class="small" id="last_error"></div></div>
<div class="small" style="text-align:center;margin-top:20px">Atualização automática · 5 segundos · painel somente leitura</div>
</main>
<script>
const $=id=>document.getElementById(id);
const money=n=>n==null?"—":Number(n).toLocaleString("en-US",{style:"currency",currency:"USD"});
const val=(id,n,d=2)=>$(id).textContent=n==null?"—":Number(n).toFixed(d);
async function load(){
 try{
  const response=await fetch("/api/dashboard",{cache:"no-store"});
  if(!response.ok)throw new Error("HTTP "+response.status);
  const d=await response.json();
  $("connection").textContent="Conectado";
  $("updated").textContent="Atualizado "+new Date(d.updated_at).toLocaleTimeString();
  $("price").textContent=money(d.price);
  $("mode").textContent=d.mode==="LIVE"?"REAL":"PAPER";
  $("mode").className="v "+(d.mode==="LIVE"?"amber":"green");
  $("mode_note").textContent=d.live_strategy_enabled?"Estratégia habilitada":"Ordens reais bloqueadas";
  $("runtime").textContent=d.runtime||"—";
  const p=d.pine_scalping_candidate||{};
  const signal=p.signal||"Aguardando candles";
  $("signal").textContent=signal;
  $("signal").className="v "+(signal==="BUY"?"green":signal==="SELL"?"red":"amber");
  $("reason").textContent=p.reason||"Aguardando 22 candles de 1 minuto fechados.";
  $("midline").textContent=money(p.mid_line);
  $("range_high").textContent=money(p.range_high);
  $("range_low").textContent=money(p.range_low);
  val("ema_fast",p.ema_fast);val("ema_slow",p.ema_slow);val("rsi",p.rsi);
  val("volume_ratio",p.volume_ratio,2);
  if(p.volume_ratio!=null)$("volume_ratio").textContent+="x";
  $("atr").textContent=money(p.atr);
  const plan=p.plan||{};
  const position=d.position||{};
  $("stop").textContent=money(position.stop??plan.initial_stop);
  $("target").textContent=money(position.target??plan.take_profit);
  $("breakeven").textContent=money(position.breakeven_trigger_price??plan.breakeven_trigger_price);
  $("position").textContent=position.is_open?(position.breakeven_active?"LONG · breakeven":"LONG · OCO ativa"):"Sem posição";
  $("bar_time").textContent=p.bar_open_time_ms?"Último candle fechado: "+new Date(p.bar_open_time_ms).toLocaleString():"Aguardando histórico de candles fechados.";
  $("safety").textContent=(d.safety||[]).join(" · ");
  $("last_error").textContent=d.last_error||"";
 }catch(error){
  $("connection").textContent="Sem conexão";
  $("updated").textContent=error.message;
 }
}
load();setInterval(load,5000);
</script></body></html>"""


def _read_state(con, table):
    try:
        row = con.execute("SELECT payload FROM " + table + " WHERE id=1").fetchone()
        return json.loads(row[0]) if row else {}
    except sqlite3.Error:
        return {}


def dashboard_snapshot(con, exchange=None, live_mode=False):
    """Return only public market/selected-strategy diagnostics, never account data."""
    state = _read_state(con, "live_state" if live_mode else "bot_state")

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
        "Estratégia ativa no worker: BTC 1m Spot Linha Azul 15 candles",
        "Somente compra Spot; sem short, margem ou alavancagem",
        "Entradas somente após sinal confirmado em candle 1m fechado",
        "Stop e alvo protegidos por OCO na Binance.US",
        "Breakeven substitui a OCO depois de 50% do alvo",
        "Venda pela Linha Azul desativada conforme o Pine fornecido",
        "Painel somente leitura; não envia ordens",
    ]
    live_strategy_enabled = os.getenv("LIVE_STRATEGY_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")
    if live_mode:
        safety.append("Conectado ao modo REAL da Binance.US")
        safety.append("Execução da estratégia habilitada" if live_strategy_enabled else "Execução real bloqueada: LIVE_STRATEGY_ENABLED não está true")
    else:
        safety.append("Modo PAPER: nenhuma ordem real")

    position_data = state.get("position") or {}
    position = None
    if position_data:
        position = {
            "is_open": True,
            "stop": position_data.get("stop"),
            "target": position_data.get("target"),
            "breakeven_trigger_price": position_data.get("breakeven_trigger_price"),
            "breakeven_active": bool(position_data.get("breakeven_active")),
            "protection_status": position_data.get("protection_status"),
        }

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "LIVE" if live_mode else "PAPER",
        "live_strategy_enabled": live_strategy_enabled,
        "runtime": runtime,
        "last_cycle_at": state.get("last_cycle_at"),
        "last_signal": state.get("last_signal", "HOLD"),
        "strategy_reason": state.get("strategy_reason", ""),
        "pine_scalping_candidate": state.get("pine_scalping_candidate"),
        "position": position,
        "last_error": state.get("last_error", ""),
        "price": price,
        "safety": safety,
    }


def make_handler(database_path, exchange, live_mode):
    """Build a read-only HTTP handler that uses a separate SQLite connection per request."""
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

            if path in ("/", "/index.html"):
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
                snapshot = {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "mode": "LIVE" if live_mode else "PAPER",
                    "live_strategy_enabled": False,
                    "runtime": "Indisponível",
                    "last_cycle_at": None,
                    "last_signal": "HOLD",
                    "pine_scalping_candidate": None,
                    "position": None,
                    "last_error": "Banco de dados não possui caminho de arquivo.",
                    "price": None,
                    "safety": ["Painel somente leitura", "Leitura do banco indisponível"],
                }

            data = json.dumps(snapshot, separators=(",", ":"), default=str).encode("utf-8")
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
            rows = connection.execute("PRAGMA database_list").fetchall()
            database_path = next(
                (row[2] for row in rows if row[1] == "main" and row[2]),
                "",
            )
        except sqlite3.Error:
            database_path = ""

    port = int(os.getenv("PORT", "8080"))
    server = ThreadingHTTPServer(
        ("0.0.0.0", port),
        make_handler(database_path, exchange, live_mode),
    )
    server.daemon_threads = True
    Thread(target=server.serve_forever, name="dashboard", daemon=True).start()
    return server
