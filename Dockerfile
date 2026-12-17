FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BOT_MODE=live \
    DRY_RUN=false \
    LIVE_TRADING_ENABLED=false \
    LIVE_STRATEGY_ENABLED=false \
    AI_TRADE_GATE_ENABLED=false \
    DB_PATH=/data/paper_daytrader.sqlite3
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN python -m unittest discover -s tests -v
RUN useradd --create-home --uid 10001 bot && mkdir -p /data && chown -R bot:bot /app /data
CMD ["sh", "-c", "chown -R bot:bot /data && exec su -s /bin/sh bot -c 'exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080}'"]
