"""Read-only status page for the single selected BTC 1m Blue Line Spot strategy."""
import json
import math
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
.chart-wrap{background:#0a1221;border:1px solid var(--line);border-radius:14px;overflow:hidden;padding:10px}
.chart-head{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
.chart-canvas{display:block;width:100%;height:410px}
.chart-meta{font-size:12px;color:var(--muted)}
.chart-legend{display:flex;gap:12px;flex-wrap:wrap;font-size:12px;color:var(--muted);margin-top:8px}
.legend-dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}
.activity-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.activity-item{border:1px solid var(--line);border-radius:10px;padding:10px 12px;background:#101a2d;min-width:0}
.activity-title{font-size:13px;font-weight:650;display:flex;justify-content:space-between;gap:10px}
.activity-time,.activity-reason{font-size:11px;color:var(--muted);margin-top:4px;overflow-wrap:anywhere}
.activity-buy{color:var(--green)}.activity-sell,.activity-alert{color:var(--red)}.activity-be{color:#b8a2ff}.activity-wait{color:var(--amber)}
.chart-legend span{white-space:nowrap}
@media(max-width:600px){.activity-list{grid-template-columns:1fr}.chart-canvas{height:340px}}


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
<div class="section"><h2>Saldo da carteira Binance.US</h2><span class="pill" id="wallet-status">Consultando conta…</span></div>
<div class="grid">
  <div class="card"><div class="k">USD livre</div><div class="v" id="wallet-usd-free">—</div></div>
  <div class="card"><div class="k">USD bloqueado</div><div class="v" id="wallet-usd-locked">—</div></div>
  <div class="card"><div class="k">BTC livre</div><div class="v" id="wallet-btc-free">—</div></div>
  <div class="card"><div class="k">BTC bloqueado</div><div class="v" id="wallet-btc-locked">—</div></div>
</div>
<div class="small" id="wallet-updated">Os valores são consultados diretamente na conta Spot autenticada. Painel somente leitura.</div>
<div class="section"><h2>Gráfico ao vivo · BTC/USD</h2><span class="pill" id="chart-status">Conectando à Binance.US…</span></div>
<div class="chart-wrap">
  <div class="chart-head">
    <div><div class="k">BTC/USD · candles de 1 minuto</div><div class="v" id="chart-price">—</div></div>
    <div class="chart-meta" id="chart-updated">Carregando candles reais da Binance.US…</div>
  </div>
  <canvas id="tradeChart" class="chart-canvas" aria-label="Gráfico ao vivo de candles BTC/USD com Linha Azul e níveis de operação"></canvas>
  <div class="chart-legend">
    <span><i class="legend-dot" style="background:#3bd69f"></i>Candle alta / compra</span>
    <span><i class="legend-dot" style="background:#ff6877"></i>Candle baixa / venda</span>
    <span><i class="legend-dot" style="background:#3988ff"></i>Linha Azul / meio 15</span>
    <span><i class="legend-dot" style="background:#f5c451"></i>EMA 9</span>
    <span><i class="legend-dot" style="background:#c28cff"></i>EMA 21</span>
    <span><i class="legend-dot" style="background:#8c9aad"></i>Máxima / mínima 15</span>
    <span><i class="legend-dot" style="background:#ff6877"></i>Stop Loss</span>
    <span><i class="legend-dot" style="background:#3bd69f"></i>Take Profit</span>
    <span><i class="legend-dot" style="background:#e6edf7"></i>Entrada</span>
    <span><i class="legend-dot" style="background:#b8a2ff"></i>Breakeven</span>
    <span><i class="legend-dot" style="background:#ffc66d"></i>Volume</span>
  </div>
  <div class="chart-meta" id="chart-position">Sem posição aberta no robô.</div>
  <div class="chart-meta" id="chart-signal-reason" style="margin-top:8px">Aguardando sinal calculado no último candle fechado.</div>
</div>
<div class="section"><h2>Histórico visual de compras, vendas e proteções</h2><span class="pill">Eventos reais do robô</span></div>
<div class="activity-list" id="trade-events"><div class="activity-item">Carregando histórico do robô…</div></div>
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
<div class="card"><div id="safety" class="muted">—</div></div>
<div class="small" style="text-align:center;margin-top:20px">Atualização automática · 5 segundos · painel somente leitura</div>
</main>
<script>
const $=id=>document.getElementById(id);
const money=n=>n==null?"—":Number(n).toLocaleString("en-US",{style:"currency",currency:"USD"});
const val=(id,n,d=2)=>$(id).textContent=n==null?"—":Number(n).toFixed(d);
let lastChartData=null;
function emaSeries(values,period){
 const alpha=2/(period+1),out=[];let previous=null;
 values.forEach(v=>{previous=previous==null?v:alpha*v+(1-alpha)*previous;out.push(previous);});
 return out;
}
function rollingLines(bars,period){
 const mid=[],upper=[],lower=[];
 bars.forEach((bar,i)=>{
  const window=bars.slice(Math.max(0,i-period+1),i+1);
  const hi=Math.max(...window.map(x=>x.high)),lo=Math.min(...window.map(x=>x.low));
  upper.push(hi);lower.push(lo);mid.push((hi+lo)/2);
 });
 return {mid,upper,lower};
}
function chartEventList(events){
 const root=$("trade-events");if(!root)return;
 const selected=(events||[]).filter(e=>["ENTRY","EXIT","BREAKEVEN","ALERT","BLOCKED","BUY_SIGNAL","WEBHOOK"].includes(e.marker)).slice(-14).reverse();
 root.replaceChildren();
 if(!selected.length){const empty=document.createElement("div");empty.className="activity-item";empty.textContent="Ainda não existem compras, vendas ou proteções registradas no histórico recente.";root.appendChild(empty);return;}
 selected.forEach(e=>{
  const card=document.createElement("div");card.className="activity-item";
  const title=document.createElement("div");title.className="activity-title";
  const label=document.createElement("span");label.textContent=e.label||e.kind;
  label.className= e.marker==="ENTRY"||e.marker==="BUY_SIGNAL"?"activity-buy":
   e.marker==="EXIT"?"activity-sell":e.marker==="BREAKEVEN"?"activity-be":
   e.marker==="ALERT"?"activity-alert":"activity-wait";
  const price=document.createElement("span");price.textContent=e.price==null?"":money(e.price);
  title.append(label,price);
  const time=document.createElement("div");time.className="activity-time";time.textContent=new Date(e.timestamp*1000).toLocaleString("pt-BR");
  const reason=document.createElement("div");reason.className="activity-reason";reason.textContent=e.reason||"Registro de evento do robô.";
  card.append(title,time,reason);root.appendChild(card);
 });
}
function drawTradeChart(payload){
 const canvas=$("tradeChart");if(!canvas)return;
 const rect=canvas.getBoundingClientRect(),w=Math.max(320,rect.width),h=Math.max(280,rect.height),dpr=window.devicePixelRatio||1;
 canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);
 const ctx=canvas.getContext("2d");ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,w,h);
 const allBars=payload.bars||[],visibleStart=Math.max(0,allBars.length-100);
 const bars=allBars.slice(visibleStart),events=payload.activity||[];
 if(!bars.length){ctx.fillStyle="#8fa1bd";ctx.fillText("Aguardando candles da Binance.US…",20,35);return;}
 const pos=payload.position||null,signal=payload.strategy_signal||{},plan=signal.plan||null;
 const closes=allBars.map(b=>b.close),ema9=emaSeries(closes,9).slice(visibleStart),ema21=emaSeries(closes,21).slice(visibleStart);
 const range=rollingLines(allBars,15),blue=range.mid.slice(visibleStart),rangeHigh=range.upper.slice(visibleStart),rangeLow=range.lower.slice(visibleStart);
 const levels=[];
 if(pos){[pos.entry,pos.stop,pos.target,pos.breakeven].forEach(v=>{if(v!=null)levels.push(Number(v));});}
 if(plan){[plan.reference_entry,plan.initial_stop,plan.take_profit,plan.breakeven_trigger_price].forEach(v=>{if(v!=null)levels.push(Number(v));});}
 if(payload.current_price!=null)levels.push(Number(payload.current_price));
 events.forEach(e=>{if(e.price!=null&&e.marker!=="WAIT")levels.push(Number(e.price));});
 let low=Math.min(...bars.map(b=>b.low),...levels),high=Math.max(...bars.map(b=>b.high),...levels);
 if(!Number.isFinite(low)||!Number.isFinite(high)){low=0;high=1;}
 const pad=(high-low||1)*0.10;low-=pad;high+=pad;
 const left=78,right=20,top=18,bottom=34,plotW=w-left-right,plotH=h-top-bottom;
 const priceBottom=top+plotH*.77,priceH=priceBottom-top,volTop=priceBottom+8,volBottom=h-bottom-8;
 const y=v=>top+(high-v)/(high-low)*priceH,x=i=>left+(i+.5)*plotW/bars.length;
 const minVisibleTime=bars[0].time,maxVisibleTime=bars[bars.length-1].time+60;
 const eventX=e=>{
  const t=Number(e.bar_time??e.timestamp);
  if(!Number.isFinite(t)||t<minVisibleTime-60||t>maxVisibleTime+60)return null;
  let index=0,best=Infinity;
  bars.forEach((bar,i)=>{const diff=Math.abs(bar.time-t);if(diff<best){best=diff;index=i;}});
  return x(index);
 };
 ctx.font="11px system-ui";ctx.textBaseline="middle";
 for(let i=0;i<=4;i++){
  const value=high-(high-low)*i/4,yy=y(value);
  ctx.strokeStyle="#26334d";ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(left,yy);ctx.lineTo(w-right,yy);ctx.stroke();
  ctx.fillStyle="#9aabc3";ctx.textAlign="right";ctx.fillText("$"+value.toLocaleString("en-US",{maximumFractionDigits:2}),left-8,yy);
 }
 // Volume histogram under the price chart.
 const maxVol=Math.max(...bars.map(b=>b.volume),1),barW=Math.max(2,Math.min(10,plotW/bars.length*.68));
 bars.forEach((bar,i)=>{
  const xx=x(i),vh=(bar.volume/maxVol)*(volBottom-volTop),up=bar.close>=bar.open;
  ctx.fillStyle=up?"rgba(59,214,159,.34)":"rgba(255,104,119,.34)";
  ctx.fillRect(xx-barW/2,volBottom-vh,barW,vh);
 });
 ctx.strokeStyle="#31415b";ctx.setLineDash([2,4]);ctx.beginPath();ctx.moveTo(left,priceBottom);ctx.lineTo(w-right,priceBottom);ctx.stroke();ctx.setLineDash([]);
 // Candlesticks.
 bars.forEach((bar,i)=>{
  const xx=x(i),up=bar.close>=bar.open,color=up?"#3bd69f":"#ff6877";
  ctx.strokeStyle=color;ctx.lineWidth=1.2;ctx.beginPath();ctx.moveTo(xx,y(bar.high));ctx.lineTo(xx,y(bar.low));ctx.stroke();
  const bodyTop=y(Math.max(bar.open,bar.close)),bodyBottom=y(Math.min(bar.open,bar.close));
  ctx.fillStyle=color;ctx.fillRect(xx-barW/2,bodyTop,barW,Math.max(1,bodyBottom-bodyTop));
 });
 const drawSeries=(values,color,width,dash=[])=>{
  ctx.save();ctx.strokeStyle=color;ctx.lineWidth=width;ctx.setLineDash(dash);ctx.beginPath();let started=false;
  values.forEach((v,i)=>{if(!Number.isFinite(Number(v)))return;const xx=x(i),yy=y(Number(v));if(!started){ctx.moveTo(xx,yy);started=true;}else ctx.lineTo(xx,yy);});
  ctx.stroke();ctx.restore();
 };
 // All Pine/strategy overlays.
 drawSeries(blue,"#3988ff",2.5);
 drawSeries(ema9,"#f5c451",1.7);
 drawSeries(ema21,"#c28cff",1.7);
 drawSeries(rangeHigh,"rgba(160,176,198,.72)",1,[5,5]);
 drawSeries(rangeLow,"rgba(160,176,198,.72)",1,[5,5]);
 const drawLevel=(value,color,label,dash=[5,4],fromX=left,toX=w-right)=>{
  const n=Number(value);if(!Number.isFinite(n)||n<=0)return;
  const yy=y(n);ctx.save();ctx.strokeStyle=color;ctx.lineWidth=1.4;ctx.setLineDash(dash);
  ctx.beginPath();ctx.moveTo(fromX,yy);ctx.lineTo(toX,yy);ctx.stroke();ctx.setLineDash([]);
  ctx.fillStyle=color;ctx.textAlign="left";ctx.textBaseline="middle";
  ctx.fillText(label+" "+money(n),left+5,Math.max(top+8,Math.min(priceBottom-8,yy-9)));ctx.restore();
 };
 // Draw each completed trade's entry/stop/target lines across its real lifetime.
 let opened=null;
 events.forEach(e=>{
  if(e.kind==="LIVE_BUY_PROTECTED")opened=e;
  if(e.kind==="LIVE_SELL"&&opened){
   const x1=eventX(opened),x2=eventX(e);
   if(x1!=null&&x2!=null&&x2>=x1){
    if(opened.price!=null)drawLevel(opened.price,"rgba(230,237,247,.8)","ENTRADA HISTÓRICA",[2,4],x1,x2);
    if(opened.stop!=null)drawLevel(opened.stop,"rgba(255,104,119,.8)","STOP HISTÓRICO",[3,5],x1,x2);
    if(opened.target!=null)drawLevel(opened.target,"rgba(59,214,159,.8)","ALVO HISTÓRICO",[3,5],x1,x2);
   }
   opened=null;
  }
 });
 if(pos){
  drawLevel(pos.entry,"#e6edf7","ENTRADA",[3,4]);
  drawLevel(pos.stop,"#ff6877","STOP LOSS",[5,4]);
  drawLevel(pos.target,"#3bd69f","TAKE PROFIT",[5,4]);
  if(pos.breakeven!=null)drawLevel(pos.breakeven,"#b8a2ff","GATILHO BE",[2,4]);
 }else if(plan){
  drawLevel(plan.reference_entry,"rgba(230,237,247,.9)","ENTRADA POTENCIAL",[2,5],x(Math.max(0,bars.length-12)),w-right);
  drawLevel(plan.initial_stop,"rgba(255,104,119,.9)","STOP POTENCIAL",[2,5],x(Math.max(0,bars.length-12)),w-right);
  drawLevel(plan.take_profit,"rgba(59,214,159,.9)","ALVO POTENCIAL",[2,5],x(Math.max(0,bars.length-12)),w-right);
  drawLevel(plan.breakeven_trigger_price,"rgba(184,162,255,.95)","GATILHO BE POTENCIAL",[2,5],x(Math.max(0,bars.length-12)),w-right);
 }
 if(payload.current_price!=null)drawLevel(payload.current_price,"#ffc66d","PREÇO ATUAL",[2,5]);
 // Historical buy signals, executed buys/sells, breakeven changes and alerts.
 events.forEach(e=>{
  const xx=eventX(e);if(xx==null)return;
  let color=null,shape="dot",label="";
  if(e.marker==="BUY_SIGNAL"){color="#3bd69f";shape="up";label="SINAL COMPRA";}
  else if(e.marker==="ENTRY"){color="#e6edf7";shape="up";label="COMPRA REAL";}
  else if(e.marker==="EXIT"){color="#ff6877";shape="down";label="VENDA REAL";}
  else if(e.marker==="BREAKEVEN"){color="#b8a2ff";shape="star";label="BREAKEVEN";}
  else if(e.marker==="ALERT"){color="#ff6877";shape="dot";label="ALERTA";}
  else if(e.marker==="BLOCKED"){color="#ffc66d";shape="dot";label="BLOQUEIO";}
  else if(e.marker==="WEBHOOK"){color="#3988ff";shape="dot";label="WEBHOOK";}
  else if(e.marker==="WAIT"){color="#9aa8ba";shape="dot";label="ANÁLISE";}
  else if(e.marker==="MANAGE"){color="#b8a2ff";shape="dot";label="GESTÃO";}
  if(!color)return;
  const price=Number(e.price),yy=Number.isFinite(price)&&price>0?y(price):(shape==="down"?priceBottom-8:priceBottom-18);
  ctx.save();ctx.fillStyle=color;ctx.strokeStyle="#0b1020";ctx.lineWidth=1.5;
  if(shape==="up"||shape==="down"){
   const direction=shape==="up"?-1:1,cy=yy+direction*11;
   ctx.beginPath();ctx.moveTo(xx,cy+direction*7);ctx.lineTo(xx-6,cy-direction*5);ctx.lineTo(xx+6,cy-direction*5);ctx.closePath();ctx.fill();ctx.stroke();
  }else if(shape==="star"){
   ctx.font="bold 16px system-ui";ctx.textAlign="center";ctx.fillText("★",xx,yy);
  }else{
   ctx.beginPath();ctx.arc(xx,yy,3.5,0,Math.PI*2);ctx.fill();ctx.stroke();
  }
  if(["BUY_SIGNAL","ENTRY","EXIT","BREAKEVEN","ALERT"].includes(e.marker)){
   ctx.font="bold 10px system-ui";ctx.textAlign="center";ctx.textBaseline="bottom";
   ctx.fillText(label,xx,Math.max(top+10,yy-9));
  }
  ctx.restore();
 });
 const labels=[bars[0],bars[Math.floor(bars.length/2)],bars[bars.length-1]];
 ctx.fillStyle="#9aabc3";ctx.textAlign="center";ctx.textBaseline="top";
 [left+5,left+plotW/2,w-right-5].forEach((xx,i)=>ctx.fillText(new Date(labels[i].time*1000).toLocaleTimeString("pt-BR",{hour:"2-digit",minute:"2-digit"}),xx,h-bottom+8));
 $("chart-price").textContent=money(payload.current_price);
 $("chart-status").textContent="AO VIVO · Binance.US";
 $("chart-updated").textContent="Atualizado "+new Date(payload.updated_at).toLocaleTimeString();
 $("chart-position").textContent=pos
  ? "POSIÇÃO LONG ABERTA · Entrada "+money(pos.entry)+" · Stop "+money(pos.stop)+" · Alvo "+money(pos.target)+(pos.breakeven_active?" · BREAKEVEN ativo":" · Breakeven aguardando")
  : "Sem posição aberta. O gráfico mostra os sinais e operações históricas disponíveis.";
 $("chart-signal-reason").textContent="Último candle fechado: "+(signal.signal||"—")+" · EMA 9 "+(signal.ema_fast==null?"—":money(signal.ema_fast))+" · EMA 21 "+(signal.ema_slow==null?"—":money(signal.ema_slow))+" · RSI "+(signal.rsi==null?"—":Number(signal.rsi).toFixed(1))+" · "+(signal.reason||"");
 chartEventList(events);
}
async function loadChart(){
 try{
  const response=await fetch("/api/chart",{cache:"no-store"});
  if(!response.ok)throw new Error("HTTP "+response.status);
  lastChartData=await response.json();drawTradeChart(lastChartData);
 }catch(error){$("chart-status").textContent="Gráfico indisponível";$("chart-updated").textContent=error.message;}
}
window.addEventListener("resize",()=>{if(lastChartData)drawTradeChart(lastChartData);});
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
  $("stop").textContent=money(p.active_stop??plan.initial_stop);
  $("target").textContent=money(p.active_target??plan.take_profit);
  $("breakeven").textContent=money(p.breakeven_trigger_price??plan.breakeven_trigger_price);
  $("position").textContent=p.signal==="IN_POSITION"?(p.breakeven_active?"LONG · breakeven":"LONG · OCO ativa"):"Sem posição";
  $("bar_time").textContent=p.bar_open_time_ms?"Último candle fechado: "+new Date(p.bar_open_time_ms).toLocaleString():"Aguardando histórico de candles fechados.";
  $("safety").textContent=(d.safety||[]).join(" · ");
  const wallet=d.wallet_balances||null;
  if(wallet&&wallet.status==="ok"){
    $("wallet-status").textContent="Conta autenticada · leitura atualizada";
    $("wallet-usd-free").textContent=money(wallet.USD.free);
    $("wallet-usd-locked").textContent=money(wallet.USD.locked);
    $("wallet-btc-free").textContent=Number(wallet.BTC.free).toFixed(8)+" BTC";
    $("wallet-btc-locked").textContent=Number(wallet.BTC.locked).toFixed(8)+" BTC";
    $("wallet-updated").textContent="Consulta privada Binance.US · "+new Date(wallet.updated_at).toLocaleTimeString();
  }else{
    $("wallet-status").textContent=wallet&&wallet.status==="error"?"Saldo indisponível":"Somente disponível no modo LIVE";
    $("wallet-updated").textContent=(wallet&&wallet.message)||"Aguardando conexão privada autenticada.";
  }
 }catch(error){
  $("connection").textContent="Sem conexão";
  $("updated").textContent=error.message;
 }
}
load();loadChart();setInterval(load,5000);setInterval(loadChart,5000);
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
    wallet_balances = {"status": "unavailable", "message": "Consulta de saldo disponível somente no modo LIVE autenticado."}
    if live_mode and exchange is not None:
        try:
            account_balance = exchange.fetch_balance()
            wallet_balances = {
                "status": "ok",
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "USD": {
                    "free": float(account_balance["USD"]["free"]),
                    "locked": float(account_balance["USD"]["locked"]),
                    "total": float(account_balance["USD"]["total"]),
                },
                "BTC": {
                    "free": float(account_balance["BTC"]["free"]),
                    "locked": float(account_balance["BTC"]["locked"]),
                    "total": float(account_balance["BTC"]["total"]),
                },
            }
        except Exception as exc:
            wallet_balances = {
                "status": "error",
                "message": "Não foi possível consultar o saldo privado da Binance.US (" + type(exc).__name__ + ").",
            }

    live_strategy_enabled = os.getenv("LIVE_STRATEGY_ENABLED", "false").strip().lower() in ("true", "1", "yes", "on")
    if live_mode:
        safety.append("Conectado ao modo REAL da Binance.US")
        safety.append("Execução da estratégia habilitada" if live_strategy_enabled else "Execução real bloqueada: LIVE_STRATEGY_ENABLED não está true")
    else:
        safety.append("Modo PAPER: nenhuma ordem real")

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "LIVE" if live_mode else "PAPER",
        "live_strategy_enabled": live_strategy_enabled,
        "runtime": runtime,
        "last_cycle_at": state.get("last_cycle_at"),
        "last_signal": state.get("last_signal", "HOLD"),
        "strategy_reason": state.get("strategy_reason", ""),
        "pine_scalping_candidate": state.get("pine_scalping_candidate"),
        "price": price,
        "wallet_balances": wallet_balances,
        "safety": safety,
    }


def dashboard_chart_snapshot(exchange, con=None, live_mode=False):
    """Return public OHLCV chart data; never expose wallet balances or private trade history."""
    if exchange is None:
        return {"updated_at": datetime.now(timezone.utc).isoformat(),
                "current_price": None, "bars": [], "position": None,
                "strategy_signal": {}, "events": [], "activity": []}
    try:
        raw_bars = exchange.fetch_ohlcv("BTC/USD", timeframe="1m", limit=120)
        bars = []
        for row in raw_bars or []:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            timestamp, open_, high, low, close, volume = row[:6]
            if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
                continue
            if not math.isfinite(float(timestamp)) or timestamp <= 0:
                continue
            if any(isinstance(value, bool) for value in (open_, high, low, close, volume)):
                continue
            try:
                values = [float(open_), float(high), float(low), float(close), float(volume)]
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(math.isfinite(value) for value in values):
                continue
            open_value, high_value, low_value, close_value, volume_value = values
            if min(values[:4]) <= 0 or volume_value < 0:
                continue
            if high_value < max(open_value, close_value) or low_value > min(open_value, close_value):
                continue
            if high_value < low_value:
                continue
            bars.append({"time": int(timestamp // 1000), "open": open_value,
                         "high": high_value, "low": low_value,
                         "close": close_value, "volume": volume_value})
        # Normalize exchange responses before charting: chronological order,
        # one candle per timestamp, with the last valid row winning duplicates.
        bars_by_time = {bar["time"]: bar for bar in bars}
        bars = [bars_by_time[key] for key in sorted(bars_by_time)]
        price = None
        try:
            ticker = exchange.fetch_ticker("BTC/USD")
            candidate = float(ticker.get("last"))
            if math.isfinite(candidate) and candidate > 0:
                price = candidate
        except Exception:
            pass
        state = _read_state(con, "live_state" if live_mode else "bot_state") if con else {}
        # This endpoint is unauthenticated and public: never serialize wallet
        # positions, balances, or private execution history into chart responses.
        signal = state.get("pine_scalping_candidate")
        public_signal = {}
        if isinstance(signal, dict):
            for key in ("signal", "reason", "rsi", "ema_fast", "ema_slow",
                        "volume_ratio", "atr", "mid_line", "range_high", "range_low"):
                value = signal.get(key)
                if value is None or isinstance(value, str):
                    public_signal[key] = value
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    numeric_value = float(value)
                    if math.isfinite(numeric_value):
                        public_signal[key] = numeric_value
        return {"updated_at": datetime.now(timezone.utc).isoformat(),
                "current_price": price, "bars": bars, "position": None,
                "strategy_signal": public_signal, "events": [], "activity": []}
    except Exception as exc:
        return {"updated_at": datetime.now(timezone.utc).isoformat(),
                "current_price": None, "bars": [], "position": None,
                "strategy_signal": {}, "events": [], "activity": [],
                "error": type(exc).__name__}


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

            if path not in ("/api/dashboard", "/api/chart"):
                self.send_error(404)
                return

            if database_path:
                request_connection = sqlite3.connect(database_path, timeout=10)
                try:
                    request_connection.execute("PRAGMA query_only = ON")
                    if path == "/api/chart":
                        snapshot = dashboard_chart_snapshot(exchange, request_connection, live_mode)
                    else:
                        snapshot = dashboard_snapshot(request_connection, exchange, live_mode)
                finally:
                    request_connection.close()
            else:
                if path == "/api/chart":
                    snapshot = dashboard_chart_snapshot(exchange, None, live_mode)
                else:
                    snapshot = {
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                        "mode": "LIVE" if live_mode else "PAPER",
                        "live_strategy_enabled": False,
                        "runtime": "Indisponível",
                        "last_cycle_at": None,
                        "last_signal": "HOLD",
                        "pine_scalping_candidate": None,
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
