FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    OCO_DB_PATH=/tmp/oco_history.sqlite3

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY oco_engine.py oco_app.py ./

RUN mkdir -p /data && chmod 777 /data

EXPOSE 8080

CMD ["python", "oco_app.py"]
