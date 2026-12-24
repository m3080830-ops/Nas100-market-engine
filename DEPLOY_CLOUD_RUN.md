# Neptune Engine — NAS100 / Variant A

This service runs the paper-only OCO Variant A engine and its web dashboard.
It reads public MEXC Futures market data. It does not submit, cancel, or modify
real MEXC orders and does not require API keys.

## Important deployment properties

- Deploy only branch `research/live-oco-mexc`.
- One Cloud Run instance only; the engine is a single background worker.
- CPU must remain allocated outside HTTP requests (`--no-cpu-throttling`).
- The dashboard and worker run in the same container.
- SQLite currently lives under `/tmp`. Cloud Run's local filesystem is
  ephemeral: trade/event history and in-memory engine state can be lost when
  an instance is replaced. Treat the first deployment as a live-data paper
  observation, not as durable performance accounting. Persistent storage
  must be added before relying on long-term statistics.

## Create and deploy

Run from the repository root in Google Cloud Shell after selecting the
correct Google Cloud project:

```bash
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
  --set-env-vars POLL_SECONDS=10,OCO_DB_PATH=/tmp/oco_history.sqlite3
```

Replace `YOUR_REGION` with the Cloud Run region selected for the project.
Do not paste API keys or secrets: this paper-data service does not use them.

## Verify

```bash
SERVICE_URL=$(gcloud run services describe neptune-nas100-variant-a --region YOUR_REGION --format='value(status.url)')
echo "$SERVICE_URL"
curl -fsS "$SERVICE_URL/health"
curl -fsS "$SERVICE_URL/api/state"
gcloud run services logs read neptune-nas100-variant-a --region YOUR_REGION --limit 100
```

Open the printed HTTPS URL in a browser to view the dashboard.

## Stop / rollback

To switch traffic to the latest revision:

```bash
gcloud run services update-traffic neptune-nas100-variant-a --region YOUR_REGION --to-latest
```

To roll traffic back to a specific revision, use `--to-revisions` with the
intended revision name and traffic percentage. For example:

```bash
gcloud run services update-traffic neptune-nas100-variant-a --region YOUR_REGION --to-revisions REVISION_NAME=100
```

To stop the service entirely, delete it only after confirming the service name
and region:

```bash
gcloud run services delete neptune-nas100-variant-a --region YOUR_REGION
```
