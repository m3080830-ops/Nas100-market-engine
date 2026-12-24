FROM python:3.11-slim
WORKDIR /app
COPY main.py oco_app.py oco_engine.py ./
ENV PYTHONUNBUFFERED=1
CMD ["python", "oco_app.py"]
