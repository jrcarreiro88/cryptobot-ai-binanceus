FROM python:3.12-slim
# Use the dashboard Flask app as the web entrypoint (not bot:app).
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py btc_1m_pro.py market_data.py candlestick_patterns.py live_execution.py dashboard.py dashboard.html ./
CMD ["gunicorn", "--workers", "1", "--threads", "8", "--bind", "0.0.0.0:8080", "dashboard:app"]
