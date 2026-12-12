"""Read-only, token-protected dashboard for BTC Day Trader."""
import json
import os
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlparse


HTML = r"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#0b1020"><title>BTC Day Trader | Painel</title>
<style>
:root{color-scheme:dark;--bg:#0b1020;--panel:#121a2d;--line:#26334d;--muted:#8fa1bd;--text:#edf3ff;--green:#35d39a;--red:#ff6d7a;--blue:#74a7ff;--amber:#ffc66d}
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
table{width:100%;border-collapse:collapse;min-width:650px}th,td{text-align:left;padding:12px 10px;border-bottom:1px solid var(--line);font-size:13px;white-space:nowrap}
th{color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.scroll{overflow:auto}.empty{padding:22px;text-align:center;color:var(--muted)}button{background:#203252;border:1px solid #36517d;color:var(--text);padding:9px 13px;border-radius:9px;font-weight:600}
.login{position:fixed;inset:0;background:#070b14ee;display:grid;place-items:center;padding:20px;z-index:5}.loginbox{max-width:390px;width:100%;background:var(--panel);border:1px solid var(--line);border-radius:18px;padding:24px}
input{width:100%;background:#0b1324;border:1px solid var(--line);border-radius:9px;color:white;padding:12px;margin:12px 0}
@media(max-width:850px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.two{grid-template-columns:1fr}}
@media(max-width:470px){main{padding:17px 12px 40px}.grid{gap:8px}.card{padding:13px}.v{font-size:20px}.pos{grid-template-columns:1fr 1fr}}
</style></head><body>
<div class="login" id="login"><div class="loginbox"><h2>Acesso ao painel</h2><p class="muted">Digite o token privado do painel. Ele não será salvo no navegador.</p><input id="token" type="password" autocomplete="off" placeholder="Token de acesso"><button id="enter">Entrar</button><p class="small" id="loginerr"></p></div></div>
<main><div class="top"><div><h1>BTC Day Trader</h1><div class="sub">Painel de operações · Opening Range Reversal · Binance.US · BTC/USD</div></div><div><div class="status"><span class="dot"></span><span id="connection">Conectando…</span></div><div class="small" id="updated">—</div></div></div>
<div class="grid">
<div class="card"><div class="k">Preço BTC/USD</div><div class="v" id="price">—</div><div class="small">Cotação pública</div></div>
<div class="card"><div class="k">Modo do robô</div><div class="v" id="mode">—</div><div class="small" id="runtime">—</div></div>
<div class="card"><div class="k">Resultado realizado</div><div class="v" id="pnl">—</div><div class="small">Hoje · após taxas registradas</div></div>
<div class="card"><div class="k">Exposição do robô</div><div class="v" id="exposure">—</div><div class="small">Limite máximo US$ 20</div></div>
</div>
<div class="section"><h2>Posição atual</h2><span class="pill" id="protection">Sem posição</span></div>
<div class="card"><div class="pos">
<div><div class="k">Preço de entrada</div><div class="v" id="entry">—</div></div>
<div><div class="k">Quantidade BTC</div><div class="v" id="qty">—</div></div>
<div><div class="k">Custo de entrada</div><div class="v" id="cost">—</div></div>
<div><div class="k">Stop-loss</div><div class="v amber" id="stop">—</div></div>
<div><div class="k">Alvo de venda</div><div class="v" id="target">—</div></div>
<div><div class="k">OCO Binance.US</div><div class="v" id="oco">—</div></div>
</div></div>
<div class="section"><h2>Saldos</h2><span class="pill">Somente leitura</span></div>
<div class="two"><div class="card"><div class="k">USD livre / caixa paper</div><div class="v" id="usd">—</div></div><div class="card"><div class="k">BTC livre na conta</div><div class="v" id="btc">—</div><div class="small">No modo paper, saldo real não é consultado</div></div></div>
<div class="section"><h2>Histórico de operações</h2><span class="pill" id="eventcount">0 eventos</span></div>
<div class="card scroll"><table><thead><tr><th>Horário</th><th>Evento</th><th>Preço</th><th>Quantidade</th><th>Valor</th><th>Resultado</th><th>Detalhes</th></tr></thead><tbody id="events"><tr><td colspan="7" class="empty">Carregando…</td></tr></tbody></table></div>
<div class="section"><h2>Estado e segurança</h2></div><div class="card"><div id="safety" class="muted">—</div><hr style="border-color:var(--line);margin:14px 0"><div class="k">Último ciclo / sinal</div><div id="diagnostics" style="overflow-wrap:anywhere">—</div><div class="small" id="last_error"></div></div>
<div class="section"><h2>Diagnóstico detalhado da estratégia</h2><span class="pill" id="score">—</span></div>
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
  <div class="small">Sinais somente para leitura. O BTC Brain não envia ordens reais.</div>
</div>
<div class="small" style="text-align:center;margin-top:20px">Atualização automática · 5 segundos · Painel não envia ordens</div>
</main>
<script>
let accessToken="";
const $=id=>document.getElementById(id);
const money=n=>n==null?"—":Number(n).toLocaleString("en-US",{style:"currency",currency:"USD"});
const num=(n,d=8)=>n==null?"—":Number(n).toLocaleString("en-US",{maximumFractionDigits:d});
const set=(id,value)=>$(id).textContent=value??"—";
async function load(){
 try{
  const r=await fetch("/api/dashboard",{headers:{Authorization:"Bearer "+accessToken},cache:"no-store"});
  if(r.status===401){$("login").style.display="grid";$("loginerr").textContent="Token inválido ou expirado.";return}
  if(!r.ok)throw new Error("HTTP "+r.status);
  const d=await r.json();$("login").style.display="none";
  set("connection","Conectado");set("updated","Atualizado "+new Date(d.updated_at).toLocaleTimeString());
  set("price",money(d.price));set("mode",d.mode==="LIVE"?"REAL":"PAPER");
  $("mode").className="v "+(d.mode==="LIVE"?"amber":"green");
  set("runtime",d.runtime);set("pnl",money(d.daily_pnl));$("pnl").className="v "+(d.daily_pnl>=0?"green":"red");
  set("exposure",money(d.exposure));const p=d.position;
  set("entry",p?money(p.entry):"—");set("qty",p?num(p.qty):"—");set("cost",p?money(p.quoteCost??p.cost):"—");
  set("stop",p?money(p.stop):"—");set("target",p?money(p.target):"—");
  set("oco",p?(p.protection||"Paper"):"—");
  set("protection",p?(p.protection==="CONFIRMED"?"Stop confirmado na corretora":p.protection||"Proteção pendente"):"Sem posição aberta");
  set("usd",money(d.balances?.usd??d.paper_cash));set("btc",d.balances?num(d.balances.btc):"Não consultado");
  const ev=$("events");ev.innerHTML="";
  for(const e of d.events){const tr=document.createElement("tr");const vals=[new Date(e.ts).toLocaleString(),e.kind,e.price==null?"—":money(e.price),e.qty==null?"—":num(e.qty),e.value==null?"—":money(e.value),e.pnl==null?"—":money(e.pnl),e.detail||"—"];for(const v of vals){const td=document.createElement("td");td.textContent=v;tr.appendChild(td)}ev.appendChild(tr)}
  if(!d.events.length)ev.innerHTML='<tr><td colspan="7" class="empty">Nenhuma operação registrada ainda.</td></tr>';
  set("eventcount",d.events.length+" eventos");
  set("safety",d.safety.join(" · "));
  const cycle=d.last_cycle_at?new Date(d.last_cycle_at).toLocaleString():"Nenhum ciclo concluído registrado";
  set("diagnostics",cycle+" · Sinal: "+(d.last_signal||"—"));
  set("last_error",d.halt_reason||d.last_error||"Sem erro registrado");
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
 }catch(e){set("connection","Sem conexão");set("updated",e.message)}
}
$("enter").addEventListener("click",async()=>{accessToken=$("token").value.trim();if(!accessToken)return;await load()});
$("token").addEventListener("keydown",e=>{if(e.key==="Enter")$("enter").click()});
setInterval(()=>{if(accessToken)load()},5000);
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
    live = _read_state(con, "live_state")
    paper = _read_state(con, "bot_state")
    state = live if live_mode else paper
    pos = state.get("position")
    events = _event_rows(con, "live_events", 100) if live_mode else _event_rows(con, "events", 100)
    formatted = []
    for event in events:
        p = event["payload"]
        formatted.append({
            "ts": event["ts"], "kind": event["kind"],
            "price": p.get("price", p.get("entry", p.get("avgPrice"))),
            "qty": p.get("qty", p.get("executedQty", p.get("remainingQty"))),
            "value": p.get("quoteCost", p.get("quote", p.get("exitQuoteNet", p.get("notional")))),
            "pnl": p.get("netPnl", p.get("net_pnl", p.get("realizedNetPnl"))),
            "detail": p.get("reason", p.get("protection", p.get("status", "")))
        })
    price = None
    balances = None
    if exchange is not None:
        try:
            price = float(exchange.fetch_ticker("BTC/USD")["last"])
        except Exception:
            pass
        if live_mode:
            try:
                b = exchange.fetch_balance()
                balances = {
                    "usd": float((b.get("USD") or {}).get("free") or 0),
                    "btc": float((b.get("BTC") or {}).get("free") or 0)
                }
            except Exception:
                balances = None
    exposure = float((pos or {}).get("quoteCost", (pos or {}).get("cost", 0)) or 0)
    safety = [
        "Somente BTC/USD spot",
        "Máximo US$ " + os.getenv("MAX_ORDER_USD", "15") + " por ordem",
        "Exposição máxima US$ " + os.getenv("MAX_EXPOSURE_USD", "20"),
        "Sem alavancagem ou saques",
        "Painel somente leitura"
    ]
    if live_mode:
        if state.get("setup_required"):
            safety.append("Aguardando credenciais Binance.US; nenhuma ordem será enviada")
        else:
            safety.append("Robô pausado" if state.get("halted") else "Serviço LIVE conectado")
        if os.getenv("LIVE_STRATEGY_ENABLED", "false").lower() not in ("true", "1", "yes", "on"):
            safety.append("Ordens reais bloqueadas até validação histórica da nova estratégia")
        safety.append("BTC Brain AI: análise horária somente para leitura; sem envio de ordens")
        if state.get("halt_reason"):
            safety.append("Motivo da pausa: " + str(state.get("halt_reason"))[:180])
        if pos:
            safety.append("Proteção OCO: " + str(pos.get("protection", "não confirmada")))
    else:
        safety.append("Modo simulado: nenhuma ordem real")
    runtime = (
        "Aguardando credenciais" if state.get("setup_required") else
        ("Pausado por segurança" if state.get("halted") else "Ativo")
    )
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "LIVE" if live_mode else "PAPER",
        "runtime": runtime,
        "halt_reason": state.get("halt_reason", ""),
        "last_error": state.get("last_error", ""),
        "last_cycle_at": state.get("last_cycle_at"),
        "last_signal": state.get("last_signal"),
        "strategy_diagnostics": state.get("strategy_diagnostics", {}),
        "strategy_reason": state.get("strategy_reason", ""),
        "confluence_score": state.get("confluence_score"),
        "required_confluences": state.get("required_confluences"),
        "btc_brain": state.get("btc_brain"),
        "price": price, "daily_pnl": float(state.get("daily_pnl", 0) or 0),
        "exposure": exposure, "position": pos,
        "paper_cash": paper.get("cash") if not live_mode else None,
        "balances": balances, "events": formatted, "safety": safety
    }


def make_handler(connection, exchange, token, live_mode):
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
            supplied = self.headers.get("Authorization", "")
            if not token or not secrets.compare_digest(supplied, "Bearer " + token):
                self.send_error(401)
                return
            data = json.dumps(
                dashboard_snapshot(connection, exchange, live_mode),
                separators=(",", ":"), default=str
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
    token = os.getenv("DASHBOARD_TOKEN", "").strip()
    if not token:
        raise RuntimeError("DASHBOARD_TOKEN ausente; painel público não será iniciado sem autenticação.")
    live_mode = (
        os.getenv("DRY_RUN", "true").strip().lower() not in ("true", "1", "yes", "on")
        and os.getenv("LIVE_TRADING_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")
    )
    port = int(os.getenv("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(connection, exchange, token, live_mode))
    server.daemon_threads = True
    Thread(target=server.serve_forever, name="dashboard", daemon=True).start()
    return server
