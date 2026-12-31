#!/usr/bin/env bash
# Stage (and optionally promote) the Cloud Run front door for the self-hosted Hermes functions.
#   deploy/gcp/functions-gateway/deploy.sh            # new revision, 0% traffic, tagged
#   PROMOTE=1 deploy/gcp/functions-gateway/deploy.sh  # then 100% to latest
# Rollback: gcloud run services update-traffic loudmusic-functions --region us-central1 --to-revisions <old>=100
set -euo pipefail
PROJECT="${PROJECT:-loudmusic-471422}"; REGION="${REGION:-us-central1}"; SERVICE="${SERVICE:-loudmusic-functions}"
UPSTREAM="${UPSTREAM:-10.128.0.7:8000}"; TAG="${TAG:-candidate}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
staging=(--no-traffic --tag "$TAG")
gcloud run services describe "$SERVICE" --project "$PROJECT" --region "$REGION" >/dev/null 2>&1 || staging=()
gcloud run deploy "$SERVICE" --project "$PROJECT" --region "$REGION" --source "$here" --allow-unauthenticated \
  --network default --subnet default --vpc-egress private-ranges-only --set-env-vars "UPSTREAM=$UPSTREAM" \
  --cpu 1 --memory 256Mi --min-instances 0 --max-instances 10 --concurrency 80 --timeout 160 "${staging[@]}"
[[ "${PROMOTE:-0}" == 1 ]] && gcloud run services update-traffic "$SERVICE" --project "$PROJECT" --region "$REGION" --to-latest
gcloud run services describe "$SERVICE" --project "$PROJECT" --region "$REGION" --format='value(status.url)'
