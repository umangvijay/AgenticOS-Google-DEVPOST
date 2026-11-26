#!/usr/bin/env bash
# Image-only candidate deployment. Does not modify production traffic or workers.
set -euo pipefail
PROJECT_ID="${PROJECT_ID:-agentos-devpost}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:?Set SERVICE to agentos-api or agentos-frontend}"
IMAGE="${IMAGE:?Set IMAGE to the tested Artifact Registry image@sha256:digest}"
case "$SERVICE" in agentos-api|agentos-frontend) ;; *) echo 'Unsupported service' >&2; exit 1;; esac
if [[ ! "$IMAGE" =~ ^us-central1-docker.pkg.dev/agentos-devpost/agentos/[a-zA-Z0-9/_-]+@sha256:[a-f0-9]{64}$ ]]; then
  echo 'Use an immutable image digest from the agentos-devpost repository.' >&2; exit 1
fi
# Fail if the service does not already exist: never create a half-configured service.
gcloud run services describe "$SERVICE" --project="$PROJECT_ID" --region="$REGION" --format='value(metadata.name)' >/dev/null
gcloud run deploy "$SERVICE" --image="$IMAGE" --project="$PROJECT_ID" --region="$REGION" \
  --no-traffic --tag=catalog-candidate --quiet
gcloud run services describe "$SERVICE" --project="$PROJECT_ID" --region="$REGION" \
  --format='yaml(status.latestReadyRevisionName,status.traffic)'
