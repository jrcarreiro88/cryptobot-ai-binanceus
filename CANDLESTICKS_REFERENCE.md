# Guia ampliado de Candlesticks (OHLCV) — CryptoBot AI

Este guia reúne os conceitos fundamentais e as famílias mais usadas de candles japoneses, contexto de price action, validação, execução e testes. Não existe uma lista finita de “todos” os candles: nomes, variantes e critérios mudam entre autores e bibliotecas. O objetivo é cobrir os padrões práticos e deixar explícito o que ainda falta validar.

## 1. Estrutura de uma vela

Cada período agrega Open (abertura), High (máxima), Low (mínima), Close (fechamento) e, quando disponível, Volume (quantidade negociada).

- Corpo real: distância entre abertura e fechamento.
- Pavio superior: máxima menos o maior valor entre abertura e fechamento.
- Pavio inferior: o menor valor entre abertura e fechamento menos a mínima.
- Amplitude: máxima menos mínima.
- Razão do corpo: tamanho do corpo dividido pela amplitude.
- Posição do fechamento: (fechamento - mínima) / amplitude.
- Retorno: fechamento / abertura - 1.
- Amplitude relativa: amplitude / ATR(14).
- Corpo relativo: corpo / ATR(14).
- Volume relativo: volume / média do volume de 20 candles.

Candle verde normalmente fecha acima da abertura; vermelho fecha abaixo; doji abre e fecha quase no mesmo preço. A cor compara abertura e fechamento da mesma vela, não com o fechamento anterior. Um candle em formação ainda muda; reconhecer padrões com ele pode produzir falsos sinais.

## 2. Candles individuais

- Long Line: corpo grande em relação à amplitude; mostra deslocamento forte no período.
- Short Line: corpo pequeno; pode significar pausa, equilíbrio ou pouca atividade.
- Marubozu de alta/baixa: corpo ocupa quase toda a amplitude.
- Closing Marubozu: corpo grande que fecha próximo da máxima/mínima.
- Doji: abertura e fechamento quase iguais; indecisão, não reversão automática.
- Dragonfly Doji: doji perto da máxima, com pavio inferior longo.
- Gravestone Doji: doji perto da mínima, com pavio superior longo.
- Long-Legged Doji: pavios longos dos dois lados.
- Rickshaw Man: doji de pernas longas com corpo próximo ao centro da amplitude.
- Spinning Top: corpo pequeno e pavios dos dois lados.
- High-Wave: corpo pequeno com sombras excepcionalmente longas.
- Hammer: corpo pequeno, pavio inferior longo, após queda.
- Hanging Man: forma semelhante ao Hammer, mas após alta.
- Inverted Hammer: pavio superior longo após queda.
- Shooting Star: forma semelhante ao Inverted Hammer, mas após alta.
- Takuri: rejeição com pavio inferior excepcionalmente longo.
- Belt Hold de alta/baixa: vela longa abrindo perto de uma extremidade e fechando perto da outra.

Hammer/Hanging Man e Inverted Hammer/Shooting Star têm a mesma geometria básica em pares; a tendência anterior muda a interpretação. Todos precisam de contexto e confirmação.

## 3. Padrões de duas velas

- Bullish/Bearish Engulfing: o corpo atual envolve o corpo anterior de cor oposta; os pavios não precisam ser engolfados.
- Bullish/Bearish Harami: corpo pequeno fica dentro do corpo anterior.
- Harami Cross: a segunda vela é doji dentro do corpo anterior.
- Piercing Line: após candle vendedor, candle comprador recupera acima do ponto médio do corpo anterior.
- Dark Cloud Cover: após candle comprador, candle vendedor fecha abaixo do ponto médio do corpo anterior.
- Tweezer Bottom/Top: mínimas ou máximas próximas em velas adjacentes.
- Matching Low/High: fechamentos próximos em velas da mesma cor.
- Counterattack Lines: cores opostas e fechamentos quase iguais.
- Doji Star: doji separado por gap de um corpo longo.
- Kicking: velas longas opostas separadas por gap real.
- Separating Lines: velas opostas com aberturas semelhantes; pode representar continuação.
- Homing Pigeon: duas velas vendedoras, a segunda menor e dentro do corpo anterior.
- On-Neck, In-Neck e Thrusting: recuperação compradora que termina em níveis específicos do candle vendedor anterior; geralmente são estudados como continuação de baixa.
- Inside Bar: range inteiro da vela atual está dentro do range anterior; compressão, sem direção definida até o rompimento.
- Outside Bar: máxima maior e mínima menor que a vela anterior; expansão, direção depende do fechamento e contexto.
- Tweezer, Matching e Counterattack exigem tolerância explícita, não igualdade perfeita.
- Two Crows: família de reversão de baixa em contexto de alta; exige sequência, não apenas duas velas aleatórias.

## 4. Padrões de três velas

- Morning Star / Evening Star: corpo longo na direção da tendência, vela pequena de pausa e vela contrária que recupera/perde o ponto médio da primeira.
- Morning Doji Star / Evening Doji Star: versão com doji no meio.
- Three White Soldiers / Three Black Crows: três velas fortes consecutivas e fechamentos progressivos. Após movimento muito esticado também podem alertar exaustão.
- Three Inside Up / Down: Harami seguido de confirmação.
- Three Outside Up / Down: Engolfo seguido de confirmação.
- Advance Block: sequência de alta perde força e mostra rejeição superior.
- Deliberation / Stalled Pattern: movimento comprador perde impulso e pausa perto do topo.
- Tri-Star: três dojis próximos; rara, depende do contexto e do rompimento.
- Abandoned Baby de alta/baixa: doji isolado por gaps em sentidos opostos.
- Stick Sandwich: duas velas vendedoras com fechamento semelhante, separadas por vela compradora.
- Tasuki Gap Up/Down: gap de continuação parcialmente preenchido por candle oposto, sem fechar totalmente o gap.
- Upside/Downside Gap Three Methods: vela contrária entra no gap sem necessariamente eliminá-lo.

## 5. Padrões de quatro e cinco velas

- Three-Line Strike: três velas na direção da tendência seguidas por uma vela contrária que devolve grande parte do movimento.
- Rising Three Methods: vela compradora longa, três correções menores contidas no range inicial e nova vela compradora que fecha acima.
- Falling Three Methods: versão inversa, com vela vendedora longa, três pequenas altas contidas e nova queda.
- Mat Hold: continuação após gap, pausa/correção contida e retomada.
- Breakaway: família de cinco velas iniciada por gap e sequência de afastamento antes de uma mudança; critérios variam.
- Ladder Bottom: sequência descendente que estabiliza e passa a recuperar; definições variam.

## 6. Outras famílias encontradas em bibliotecas

A família de reconhecimento TA-Lib documenta 61 funções de padrões. Além dos clássicos, há Concealing Baby Swallow, Three Stars in the South, Hikkake e Hikkake Modificado, Identical Three Crows, Unique Three River, Upside/Downside Gap Side-by-Side White Lines, Kicking by Length, Breakaway, Stalled Pattern e outras variantes.

Bibliotecas diferentes usam limites, tendências, gaps e critérios distintos. O detector deste projeto ainda não implementa cada uma das 61 regras oficiais do TA-Lib. Padrões obscuros precisam de especificação e testes próprios antes de serem considerados reconhecidos.

## 7. Contexto necessário

O mesmo desenho pode ter leitura diferente conforme:
1. Tendência anterior: alta, baixa ou lateral, validada por estrutura de máximas/mínimas e não apenas por três cores.
2. Suporte/resistência: zonas confirmadas por várias reações, pivôs e estrutura; uma mínima isolada é somente referência.
3. Localização: meio de faixa lateral tende a ter menos vantagem que reação em nível relevante.
4. Volume: comparar com média do mesmo ativo e timeframe; volume de candle aberto está incompleto.
5. Volatilidade: ATR, amplitude e expansão/contração; pavio deve ser comparado ao comportamento normal do mercado.
6. Liquidez e spread: um padrão visual pode não ter liquidez para executar sem impacto.
7. Timeframe: 1 minuto tem mais ruído que 1 hora ou 4 horas.
8. Fechamento: confirmar somente depois do candle fechar.
9. Regime: tendência, consolidação, alta volatilidade, baixa liquidez e notícias podem alterar resultados.
10. Confirmação: fechamento seguinte, rompimento da máxima/mínima do padrão ou confirmação de volume/estrutura.

## 8. Candles, volume e fluxo

OHLCV não revela a sequência interna de negócios. Volume agregado sozinho não identifica compra agressora versus venda agressora. Para estudar fluxo, seria necessário consultar trades, agressor (se disponível), livro de ofertas, spread, profundidade, desequilíbrio bid/ask e liquidez executável. Esses dados também mudam rapidamente e podem conter ruído.

## 9. Timeframes no CryptoBot

A hierarquia atual é 4h para contexto amplo, 1h para confirmação, 15m para setup, 5m para confirmação e 1m para execução. Os períodos devem estar alinhados; dados ausentes, candles incompletos ou conflito devem produzir WAIT. Alinhamento nunca garante lucro e não substitui limites de risco, taxa, slippage, tamanho de ordem e exposição máxima.

## 10. Qualidade dos dados

Validar timestamps, timezone, intervalos faltantes, duplicatas e candles fora de ordem. Conferir máxima >= abertura/fechamento e mínima <= abertura/fechamento. Verificar unidade de volume, períodos sem negócio, candles abertos/fechados, precisão de preço, tick size, lote mínimo e dados após reconexão. Não misturar mercados/exchanges sem normalização.

## 11. Transformar um padrão em estratégia testável

1. Definir objetivamente tendência, nível, padrão, confirmação e entrada.
2. Definir saída, stop, alvo, tempo máximo e invalidação antes do teste.
3. Simular entrada no candle seguinte ou com dados intrabar; nunca negociar retroativamente no mesmo fechamento que gerou o padrão.
4. Incluir comissão de compra e venda, spread, slippage, lote mínimo, arredondamento, latência e rejeições.
5. Medir retorno líquido, expectativa por trade, profit factor, drawdown, acerto, quantidade de trades e distribuição das perdas.
6. Separar treino, validação e teste fora da amostra; fazer walk-forward.
7. Testar por timeframe, par, regime e período; medir robustez.
8. Controlar data snooping e múltiplas tentativas; não escolher apenas a configuração que melhor funcionou no passado.
9. Comparar com referência simples e com comprar/manter.
10. Validar primeiro em simulação e depois em tamanho mínimo, monitorando a diferença entre preço esperado e executado.

Taxa de acerto isolada não prova rentabilidade. Uma taxa alta pode perder dinheiro se as perdas forem grandes; uma taxa baixa pode ser lucrativa somente se ganhos médios cobrirem perdas e custos.

## 12. Implementação atual no projeto

O módulo candlestick_patterns.py reconhece formações de 1 a 5 velas usando CCXT OHLCV ou mapeamentos OHLCV. Cada resultado traz nome, viés descritivo, família, número de velas, tendência anterior estimada, necessidade de confirmação e explicação. O campo trade_signal permanece false; reconhecer um padrão não autoriza uma ordem.

Os limites geométricos são heurísticos e ajustáveis, não definições universais. Testes sintéticos cobrem os principais exemplos, mas não substituem avaliação com histórico real BTC/USD, revisão de falsos positivos e calibração por timeframe. A estratégia de ordens permanece separada do catálogo informativo.

## 13. Referências

- StockCharts ChartSchool — Introduction to Candlesticks: construção OHLC, corpo, sombras e interpretação contextual.
- StockCharts ChartSchool — Candlestick Pattern Dictionary: definições e exemplos das formações mais comuns.
- TA-Lib — biblioteca de reconhecimento de padrões com 61 funções.
- Moser & Brauneis (2026), Intraday price forecasts using candlestick patterns in cryptocurrency markets, International Review of Economics & Finance 108.
- Lu, Chen & Hsu (2015), Trend definition or holding strategy: What determines the profitability of candlestick charting?, Journal of Banking & Finance 61.
- Steve Nison, Japanese Candlestick Charting Techniques.

Análise técnica não garante resultado. Este guia não é recomendação de investimento. O robô deve preferir WAIT a uma leitura incerta e nunca ignorar taxas, slippage, limites de exposição e proteção operacional.


## 14. Como os padrões ampliados participam dos sinais reais

O robô agora separa o reconhecimento do voto direcional:
- padrões de reversão de alta só qualificam após tendência anterior de baixa;
- padrões de reversão de baixa só qualificam após tendência anterior de alta;
- padrões de continuação só qualificam quando concordam com a tendência anterior;
- dojis, formações neutras, avisos e padrões sem contexto adequado não votam em BUY ou SELL.

Mesmo um padrão qualificado não envia ordem. A decisão final ainda exige o alinhamento 4h/1h, o setup 15m, a confirmação 5m, a execução 1m, volume relativo e momentum MACD/RSI. No Spot, SELL só pode reduzir BTC pertencente a uma posição registrada pelo próprio bot e sujeito ao cálculo de custo, comissão e buffer de slippage.


## 15. BTC 1M Pro — confirmação adicional de entrada

O CryptoBot inclui a estratégia BTC 1M Pro baseada no indicador fornecido em Pine Script. Ela é calculada somente com candles de 1 minuto já fechados e exige, simultaneamente:

- cruzamento confirmado da EMA 9 acima/abaixo da EMA 21;
- fechamento acima/abaixo da VWAP da sessão e da EMA 200;
- ADX(14) acima de 22;
- ATR(14) acima da SMA(20) do próprio ATR;
- volume do candle acima de 1,2 vez a SMA(20) do volume;
- corpo do candle maior que 55% de sua amplitude;
- RSI(9) entre 53 e 75 para BUY, ou entre 25 e 47 para SELL.

A VWAP usada pelo serviço é ancorada à sessão do dia UTC, calculada com candles de 1 minuto da sessão atual. A zona de sessão pode diferir da configuração de fuso horário de um gráfico TradingView configurado manualmente. O robô busca o histórico necessário e falha em WAIT quando a sessão ou algum indicador não está disponível.

Para BTC/USD, BTC 1M Pro é uma confirmação adicional: os critérios multi-timeframe já existentes (4h/1h, 15m, 5m, candles, volume, MACD/RSI) continuam obrigatórios. O sinal isolado do indicador não envia ordem. Os limites de ordem, exposição, perda diária, controle de propriedade da posição e reconciliação de ordens permanecem inalterados.
