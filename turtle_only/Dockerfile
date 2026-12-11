FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY turtle_only/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY turtle_only/main.py ./main.py
COPY turtle_only/turtle_trading.py turtle_only/turtle_exchange_filters.py turtle_only/btc_1m_strategy.py turtle_only/btc_1m_worker.py ./
CMD ["python", "-u", "main.py"]
COPY btc_1m_pro.py bnf_elastic.py ./
COPY turtle_live_execution.py turtle_order_recovery.py ./
