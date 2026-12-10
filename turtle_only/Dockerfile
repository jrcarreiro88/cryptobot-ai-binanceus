FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY turtle_only/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY turtle_only/main.py ./main.py
COPY turtle_trading.py turtle_exchange_filters.py turtle_order_recovery.py turtle_live_execution.py ./
VOLUME ["/data"]
CMD ["python", "-u", "main.py"]
