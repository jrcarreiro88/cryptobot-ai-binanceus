FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# The isolated Block 2 app is packed in text blobs to keep the Git source self-contained.
COPY .payload /tmp/block2-payload
RUN cat /tmp/block2-payload/part-*.b64 | base64 -d | tar -xz -C /app \
    && rm -rf /tmp/block2-payload

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN python -m pip install --upgrade pip \
    && pip install -r requirements.txt \
    && pip install httpx2==2.18.1

# Starlette's current TestClient requires httpx2; run the full offline regression suite.
RUN env -u WEBHOOK_SECRET -u DASHBOARD_TOKEN -u DATABASE_PATH -u PAPER_TRADING \
    python -m unittest discover -s tests -v

# The Railway volume mounted at /data is writable by this single process.
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
