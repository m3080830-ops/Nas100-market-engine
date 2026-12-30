# NAS100 Market Engine — Variant B (paper)

The runtime uses the validated NAS100 Variant B strategy and the existing
results dashboard. It reads public MEXC Futures M1 candles and runs a paper
simulation only. It does **not** submit, cancel, or modify real MEXC orders.

## Variant B rules

- M15 range boundaries: latest confirmed M15 swing high and latest confirmed
  M15 swing low; each swing requires 3 closed candles on the left and 3 on the
  right. A pivot is used only after its right-hand confirmation candles close.
- Range width: 0.40% to 1.50%.
- Range expires 16 M15 bars after it is formed.
- Activation: price touches the range midpoint.
- OCO: paper BUY STOP at range high and SELL STOP at range low.
- Entry: earliest subsequent M1 candle that touches one boundary. If the same
  M1 candle touches both boundaries, the setup is marked ambiguous and skipped.
- Initial SL: range midpoint for both directions.
- Trailing: confirmed M1 swing 2/2; it can tighten from the first confirmed
  qualifying swing and never loosens. There is no 0.5R activation gate.
- No fixed take-profit.
- No new entry at 14:00–14:59 or 23:00–23:59 Europe/Warsaw time (DST-aware).
- Data gaps reset active setups. An open paper position is closed at the last
  valid M1 close and marked DATA_GAP.
- Only closed candles are used; no lookahead.

## Isolation and dashboard

- nas100_variant_b_strategy.py contains strategy rules only.
- nas100_variant_b_engine.py contains MEXC public-data polling, state
  persistence and paper-trade/event recording.
- oco_app.py remains the results dashboard; its layout and endpoints are
  unchanged. It connects to the Variant B database/runtime.
- The Docker image copies only the Variant B runtime and the dashboard. The
  legacy oco_engine.py, main.py, Neptune-related tests and research
  experiments are not imported by the running container.
- Variant B uses a separate database path
  /tmp/nas100_variant_b.sqlite3; it does not mix old Variant A rows with B.
  Cloud Run /tmp storage is ephemeral, so durable long-term history still
  requires persistent storage.

The existing Cloud Run service name is retained for URL compatibility. Do not
deploy this branch until its CI checks pass and the new revision is explicitly
approved.

## Build and deploy after approval

Run from the repository root in Google Cloud Shell after selecting the correct
Google Cloud project. Use branch
research/nas100-variant-b-runtime-20261230. The command below updates the
existing paper service; it does not enable real order execution.

    gcloud config get-value project
    gcloud config get-value run/region
    gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
    gcloud run deploy neptune-nas100-variant-a \
      --source . \
      --region YOUR_REGION \
      --platform managed \
      --allow-unauthenticated \
      --min 1 \
      --max 1 \
      --concurrency 10 \
      --cpu 1 \
      --memory 512Mi \
      --timeout 300 \
      --no-cpu-throttling \
      --set-env-vars POLL_SECONDS=10,NAS100_B_DB_PATH=/tmp/nas100_variant_b.sqlite3

Replace YOUR_REGION with the Cloud Run region selected for the project. No
API keys or secrets are required because this is still a paper-data service.

## Verify

    SERVICE_URL=$(gcloud run services describe neptune-nas100-variant-a --region YOUR_REGION --format='value(status.url)')
    echo "$SERVICE_URL"
    curl -fsS "$SERVICE_URL/health"
    curl -fsS "$SERVICE_URL/api/state"
    gcloud run services logs read neptune-nas100-variant-a --region YOUR_REGION --limit 100

## Rollback

The previous Cloud Run revision remains available for rollback. To switch
traffic back, use the exact previous revision name:

    gcloud run services update-traffic neptune-nas100-variant-a --region YOUR_REGION --to-revisions PREVIOUS_REVISION=100
