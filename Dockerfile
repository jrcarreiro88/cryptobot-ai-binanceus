FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DRY_RUN=true DB_PATH=/data/daytrader.sqlite3
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --create-home --uid 10001 bot && mkdir -p /data && chown -R bot:bot /app /data
CMD ["sh","-c","chown -R bot:bot /data && exec su -s /bin/sh bot -c 'exec python daytrader.py'"]
