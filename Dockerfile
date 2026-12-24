FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    OCO_DB_PATH=/tmp/oco_history.sqlite3 \
    POLL_SECONDS=10
WORKDIR /app
COPY oco_engine.py oco_app.py ./
EXPOSE 8080
CMD ["python", "oco_app.py"]
