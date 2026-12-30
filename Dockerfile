FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    NAS100_B_DB_PATH=/tmp/nas100_variant_b.sqlite3

# Variant B blocks entries by Europe/Warsaw wall-clock hour, including DST.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# The image contains only the NAS100 Variant B runtime and the existing UI.
# Legacy engines and independent strategy research modules are not imported.
COPY nas100_variant_b_strategy.py nas100_variant_b_engine.py oco_app.py ./

RUN mkdir -p /data && chmod 777 /data

EXPOSE 8080

CMD ["python", "oco_app.py"]
