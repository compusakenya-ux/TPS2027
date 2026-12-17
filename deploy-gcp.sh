#!/usr/bin/env bash
# ==============================================================================
# Decision 2027 — Elections Control HQ
# GCP Cloud Run Staging & Production Deployment Script + DockerHub Publisher
#
# Usage:
#   ./deploy-gcp.sh staging      # Deploy to Cloud Run staging (project: pkmombasa)
#   ./deploy-gcp.sh production   # Deploy to Cloud Run production (project: pkmombasa)
#   ./deploy-gcp.sh dockerhub    # Build & push pkmombasa/decision-2027:latest
# ==============================================================================

set -euo pipefail

MODE="${1:-staging}"
GCP_PROJECT_ID="${GCP_PROJECT_ID:-pkmombasa}"
GCP_REGION="${GCP_REGION:-europe-west1}"
AR_REPO="${AR_REPO:-decision-2027}"
DOCKERHUB_REPO="${DOCKERHUB_REPO:-pkmombasa/decision-2027}"
SHORT_SHA="$(git rev-parse --short HEAD 2>/dev/null || echo 'local')"

case "${MODE}" in
  staging)
    SERVICE_NAME="decision-2027-staging"
    APP_ENV="staging"
    MIN_INSTANCES="0"
    MAX_INSTANCES="3"
    ;;
  production)
    SERVICE_NAME="decision-2027"
    APP_ENV="production"
    MIN_INSTANCES="1"
    MAX_INSTANCES="10"
    ;;
  dockerhub)
    echo "==> Building Docker image: ${DOCKERHUB_REPO}:${SHORT_SHA} & :latest"
    docker build \
      -t "${DOCKERHUB_REPO}:${SHORT_SHA}" \
      -t "${DOCKERHUB_REPO}:latest" \
      .
    echo "==> Pushing to DockerHub (ensure you have run: docker login -u pkmombasa)"
    docker push "${DOCKERHUB_REPO}:${SHORT_SHA}"
    docker push "${DOCKERHUB_REPO}:latest"
    echo "==> DockerHub push complete: https://hub.docker.com/r/${DOCKERHUB_REPO}"
    exit 0
    ;;
  *)
    echo "Usage: $0 [staging|production|dockerhub]"
    exit 1
    ;;
esac

echo "=================================================================="
echo " Decision 2027 — Elections Control HQ | GCP Cloud Run Deploy"
echo " Environment : ${APP_ENV}"
echo " GCP Project : ${GCP_PROJECT_ID}"
echo " Region      : ${GCP_REGION}"
echo " Service     : ${SERVICE_NAME}"
echo " Git SHA     : ${SHORT_SHA}"
echo "=================================================================="

# 1. Select GCP project
gcloud config set project "${GCP_PROJECT_ID}"

# 2. Enable required GCP services (Cloud Run, Cloud Build, Artifact Registry, Secret Manager, Maps)
echo "==> Enabling required GCP APIs..."
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  maps-backend.googleapis.com \
  --project="${GCP_PROJECT_ID}"

# 3. Ensure Artifact Registry Docker repository exists
echo "==> Checking Artifact Registry repository '${AR_REPO}'..."
if ! gcloud artifacts repositories describe "${AR_REPO}" \
  --location="${GCP_REGION}" \
  --project="${GCP_PROJECT_ID}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" \
    --repository-format=docker \
    --location="${GCP_REGION}" \
    --description="Decision 2027 Elections Control HQ images" \
    --project="${GCP_PROJECT_ID}"
fi

# 4. Ensure required Secret Manager secrets exist (create placeholder if absent)
ensure_secret() {
  local secret_name="$1"
  local env_value="${2:-}"
  if ! gcloud secrets describe "${secret_name}" --project="${GCP_PROJECT_ID}" >/dev/null 2>&1; then
    echo "==> Creating Secret Manager secret '${secret_name}'..."
    gcloud secrets create "${secret_name}" \
      --replication-policy="automatic" \
      --project="${GCP_PROJECT_ID}"
    if [[ -n "${env_value}" ]]; then
      printf '%s' "${env_value}" | gcloud secrets versions add "${secret_name}" \
        --data-file=- \
        --project="${GCP_PROJECT_ID}"
    else
      echo "    WARNING: '${secret_name}' created without a value."
      echo "    Populate it with:"
      echo "      printf 'YOUR_VALUE' | gcloud secrets versions add ${secret_name} --data-file=- --project=${GCP_PROJECT_ID}"
    fi
  fi
}

ensure_secret "decision2027-secret-key" "${SECRET_KEY:-}"
ensure_secret "decision2027-google-maps-key" "${GOOGLE_MAPS_API_KEY:-}"
ensure_secret "decision2027-gemini-api-key" "${GEMINI_API_KEY:-}"

# 5. Grant Cloud Run runtime service account access to Secret Manager
PROJECT_NUMBER="$(gcloud projects describe "${GCP_PROJECT_ID}" --format='value(projectNumber)')"
RUNTIME_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
echo "==> Granting Secret Manager accessor role to ${RUNTIME_SA}..."
gcloud projects add-iam-policy-binding "${GCP_PROJECT_ID}" \
  --member="serviceAccount:${RUNTIME_SA}" \
  --role="roles/secretmanager.secretAccessor" \
  --quiet >/dev/null

# 6. Submit Cloud Build pipeline
echo "==> Submitting Cloud Build pipeline (cloudbuild.yaml)..."
gcloud builds submit \
  --project="${GCP_PROJECT_ID}" \
  --config="cloudbuild.yaml" \
  --substitutions="_PROJECT_ID=${GCP_PROJECT_ID},_REGION=${GCP_REGION},_AR_REPO=${AR_REPO},_SERVICE_NAME=${SERVICE_NAME},_APP_ENV=${APP_ENV},_DOCKERHUB_REPO=${DOCKERHUB_REPO},_MIN_INSTANCES=${MIN_INSTANCES},_MAX_INSTANCES=${MAX_INSTANCES},SHORT_SHA=${SHORT_SHA}" \
  .

# 7. Display deployed Cloud Run URL & verify health
SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" \
  --project="${GCP_PROJECT_ID}" \
  --region="${GCP_REGION}" \
  --format='value(status.url)')"

echo "=================================================================="
echo " Deployment Complete!"
echo " Live URL   : ${SERVICE_URL}"
echo " Health API : ${SERVICE_URL}/api/config"
echo "=================================================================="
curl --fail --silent "${SERVICE_URL}/api/config" && echo ""
