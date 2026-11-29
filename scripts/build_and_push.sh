#!/usr/bin/env bash
# ==============================================================================
# Build Multi-Stage Paralelo (Cloud Build) e Publicação no Artifact Registry
# Uso:
#   PROJECT_ID="meu-projeto-gcp" REGION="us-central1" ./scripts/build_and_push.sh
# ==============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
REGION="${REGION:-us-central1}"
AR_REPO="${AR_REPO:-banco-sd-repo}"
IMAGE_TAG="${IMAGE_TAG:-latest}"

if [ -z "$PROJECT_ID" ]; then
  echo "[ERRO] Defina PROJECT_ID (ex: export PROJECT_ID=meu-projeto-gcp)."
  exit 1
fi

REGISTRY_PREFIX="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}"

echo "======================================================================"
echo " [*] Projeto GCP       : ${PROJECT_ID}"
echo " [*] Região            : ${REGION}"
echo " [*] Artifact Registry : ${REGISTRY_PREFIX}"
echo "======================================================================"

echo "[1/3] Habilitando APIs necessárias no GCP..."
gcloud services enable \
  artifactregistry.googleapis.com \
  run.googleapis.com \
  sqladmin.googleapis.com \
  cloudbuild.googleapis.com \
  --project="$PROJECT_ID"

echo "[2/3] Garantindo repositório Docker '${AR_REPO}' no Artifact Registry..."
if ! gcloud artifacts repositories describe "$AR_REPO" --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud artifacts repositories create "$AR_REPO" \
    --repository-format=docker \
    --location="$REGION" \
    --description="Imagens Docker otimizadas (multi-stage) do Sistema Distribuído Pix" \
    --project="$PROJECT_ID"
fi

echo "[3/3] Construindo as 4 imagens multi-stage em paralelo via Cloud Build e publicando no Artifact Registry..."
gcloud builds submit . \
  --project="$PROJECT_ID" \
  --config=cloudbuild.yaml \
  --substitutions="_REGISTRY=${REGISTRY_PREFIX},_TAG=${IMAGE_TAG}"

echo "======================================================================"
echo " [SUCESSO] Todas as 4 imagens foram publicadas no Artifact Registry!"
gcloud artifacts docker images list "$REGISTRY_PREFIX" --project="$PROJECT_ID"
echo "======================================================================"
