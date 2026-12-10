FROM python:3.12-slim
# Use the dashboard Flask app as the web entrypoint (not bot:app).
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py turtle_trading.py turtle_exchange_filters.py turtle_order_recovery.py turtle_live_execution.py btc_1m_pro.py bnf_elastic.py candlestick_patterns.py live_execution.py dashboard.py dashboard.html worker_supervisor.py ./
CMD ["gunicorn", "--workers", "1", "--threads", "8", "--bind", "0.0.0.0:8080", "dashboard:app"]
