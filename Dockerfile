FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    BOT_MODE=paper \
    DRY_RUN=true \
    LIVE_TRADING_ENABLED=false \
    LIVE_STRATEGY_ENABLED=false \
    PAPER_STRATEGY_ENABLED=true \
    PAPER_INITIAL_CASH=20.00 \
    PAPER_FEE_RATE=0.001 \
    COMPOUND_ALLOC_PCT=0.95 \
    RISK_PER_TRADE_PCT=0.02 \
    MAX_DAILY_LOSS_PCT=0.05 \
    DB_PATH=/data/live_daytrader.sqlite3

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir httpx2==2.18.1

COPY . .

# Validate the exact source that will be deployed, without inheriting secrets.
RUN mkdir -p /data \
    && python -m compileall -q . \
    && env -u WEBHOOK_SECRET -u DASHBOARD_TOKEN -u DATABASE_PATH -u PAPER_TRADING \
       python -m unittest discover -s tests -v

RUN useradd --create-home --uid 10001 bot \
    && mkdir -p /data \
    && chown -R bot:bot /app /data

EXPOSE 8080
CMD ["sh", "-c", "chown -R bot:bot /data && exec su -s /bin/sh bot -c 'exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1'"]
