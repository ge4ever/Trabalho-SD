#!/usr/bin/env bash
# ==============================================================================
# Build Multi-Stage e Publicação das 4 Imagens no Google Artifact Registry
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

echo "[1/4] Habilitando APIs necessárias no GCP..."
gcloud services enable \
  artifactregistry.googleapis.com \
  run.googleapis.com \
  sqladmin.googleapis.com \
  cloudbuild.googleapis.com \
  --project="$PROJECT_ID"

echo "[2/4] Garantindo repositório Docker '${AR_REPO}' no Artifact Registry..."
if ! gcloud artifacts repositories describe "$AR_REPO" --location="$REGION" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud artifacts repositories create "$AR_REPO" \
    --repository-format=docker \
    --location="$REGION" \
    --description="Imagens Docker otimizadas (multi-stage) do Sistema Distribuído Pix" \
    --project="$PROJECT_ID"
fi

echo "[3/4] Configurando autenticação Docker no Artifact Registry..."
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet

SERVICES=(
  "account-service:account-service/Dockerfile"
  "pix-service:pix-service/Dockerfile"
  "api-gateway:gateway/Dockerfile"
  "frontend:frontend/Dockerfile"
)

echo "[4/4] Construindo e publicando as 4 imagens otimizadas..."
for entry in "${SERVICES[@]}"; do
  svc_name="${entry%%:*}"
  dockerfile_path="${entry##*:}"
  full_image="${REGISTRY_PREFIX}/${svc_name}:${IMAGE_TAG}"

  echo "----------------------------------------------------------------------"
  echo " -> Build & Push: ${svc_name} (${dockerfile_path})"
  echo "----------------------------------------------------------------------"
  docker build -f "$dockerfile_path" -t "$full_image" .
  docker push "$full_image"
done

echo "======================================================================"
echo " [SUCESSO] Todas as 4 imagens foram publicadas no Artifact Registry!"
gcloud artifacts docker images list "$REGISTRY_PREFIX" --project="$PROJECT_ID"
echo "======================================================================"
