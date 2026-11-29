#!/usr/bin/env bash
# ==============================================================================
# Implantação 100% Serverless no Google Cloud Run + Integração Cloud SQL
# Configura HTTP/2 nativo para gRPC, Startup CPU Boost (Cold Start rápido),
# Scale-to-Zero (--min-instances=0) e Variáveis de Ambiente Gerenciadas.
#
# Uso:
#   export PROJECT_ID="meu-projeto-gcp"
#   export REGION="us-central1"
#   export INSTANCE_CONNECTION_NAME="meu-projeto-gcp:us-central1:instancia-sql"
#   export DB_NAME="banco_sd"
#   export DB_USER="sd_user"
#   export DB_PASSWORD="<SUA_SENHA_DO_BANCO>"
#   export JWT_SECRET="<SEGREDO_FORTE_JWT>"
#   ./scripts/deploy_cloud_run.sh
# ==============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
REGION="${REGION:-us-central1}"
AR_REPO="${AR_REPO:-banco-sd-repo}"
IMAGE_TAG="${IMAGE_TAG:-latest}"

INSTANCE_CONNECTION_NAME="${INSTANCE_CONNECTION_NAME:?Defina INSTANCE_CONNECTION_NAME (ex: projeto:us-central1:instancia)}"
DB_NAME="${DB_NAME:-banco_sd}"
DB_USER="${DB_USER:?Defina DB_USER (ex: sd_user)}"
DB_PASSWORD="${DB_PASSWORD:?Defina DB_PASSWORD com a senha do Cloud SQL}"
JWT_SECRET="${JWT_SECRET:?Defina JWT_SECRET para assinatura dos tokens no API Gateway}"

REGISTRY_PREFIX="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}"

echo "======================================================================"
echo " Implantando Arquitetura Serverless no Google Cloud Run (${REGION})"
echo "======================================================================"

echo "[0/4] Garantindo permissão IAM Cloud SQL Client para a conta do Cloud Run..."
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/cloudsql.client" \
  --quiet >/dev/null || true

# 1. Deploy AccountService (gRPC HTTP/2 + Cloud SQL)
echo "[1/4] Implantando microsserviço 'account-service' (gRPC HTTP/2)..."
gcloud run deploy account-service \
  --image="${REGISTRY_PREFIX}/account-service:${IMAGE_TAG}" \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --platform=managed \
  --allow-unauthenticated \
  --use-http2 \
  --cpu-boost \
  --min-instances=0 \
  --max-instances=5 \
  --memory=512Mi \
  --add-cloudsql-instances="$INSTANCE_CONNECTION_NAME" \
  --set-env-vars="INSTANCE_CONNECTION_NAME=${INSTANCE_CONNECTION_NAME},DB_NAME=${DB_NAME},DB_USER=${DB_USER},DB_PASSWORD=${DB_PASSWORD}"

ACCOUNT_URL="$(gcloud run services describe account-service --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)')"
echo " -> AccountService ativo em: ${ACCOUNT_URL}"

# 2. Deploy PixService (gRPC HTTP/2 + Cloud SQL + Resiliência c/ AccountService)
echo "[2/4] Implantando microsserviço 'pix-service' (gRPC HTTP/2)..."
gcloud run deploy pix-service \
  --image="${REGISTRY_PREFIX}/pix-service:${IMAGE_TAG}" \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --platform=managed \
  --allow-unauthenticated \
  --use-http2 \
  --cpu-boost \
  --min-instances=0 \
  --max-instances=5 \
  --memory=512Mi \
  --add-cloudsql-instances="$INSTANCE_CONNECTION_NAME" \
  --set-env-vars="INSTANCE_CONNECTION_NAME=${INSTANCE_CONNECTION_NAME},DB_NAME=${DB_NAME},DB_USER=${DB_USER},DB_PASSWORD=${DB_PASSWORD},ACCOUNT_SERVICE_HOST=${ACCOUNT_URL},GRPC_MAX_ATTEMPTS=3,GRPC_INITIAL_BACKOFF_MS=350,CB_FAILURE_THRESHOLD=3,CB_RECOVERY_TIMEOUT_SEC=15"

PIX_URL="$(gcloud run services describe pix-service --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)')"
echo " -> PixService ativo em: ${PIX_URL}"

# 3. Deploy API Gateway (REST HTTPS -> gRPC TLS com Retries e Circuit Breaker)
echo "[3/4] Implantando 'api-gateway' (Flask + Gunicorn REST HTTPS)..."
gcloud run deploy api-gateway \
  --image="${REGISTRY_PREFIX}/api-gateway:${IMAGE_TAG}" \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --platform=managed \
  --allow-unauthenticated \
  --cpu-boost \
  --min-instances=0 \
  --max-instances=5 \
  --memory=512Mi \
  --set-env-vars="JWT_SECRET=${JWT_SECRET},ACCOUNT_SERVICE_HOST=${ACCOUNT_URL},PIX_SERVICE_HOST=${PIX_URL},CORS_ORIGINS=*,GRPC_MAX_ATTEMPTS=3,GRPC_INITIAL_BACKOFF_MS=350,CB_FAILURE_THRESHOLD=3,CB_RECOVERY_TIMEOUT_SEC=15"

GATEWAY_URL="$(gcloud run services describe api-gateway --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)')"
echo " -> API Gateway ativo em: ${GATEWAY_URL}"

# 4. Deploy Frontend Web (Nginx Alpine consumindo o API Gateway via HTTPS)
echo "[4/4] Implantando 'frontend' (Nginx Alpine HTTPS)..."
gcloud run deploy frontend \
  --image="${REGISTRY_PREFIX}/frontend:${IMAGE_TAG}" \
  --region="$REGION" \
  --project="$PROJECT_ID" \
  --platform=managed \
  --allow-unauthenticated \
  --cpu-boost \
  --min-instances=0 \
  --max-instances=5 \
  --memory=256Mi \
  --set-env-vars="API_GATEWAY_URL=${GATEWAY_URL}"

FRONTEND_URL="$(gcloud run services describe frontend --region="$REGION" --project="$PROJECT_ID" --format='value(status.url)')"

echo ""
echo "======================================================================"
echo " IMPLANTAÇÃO SERVERLESS CONCLUÍDA COM SUCESSO!"
echo "======================================================================"
echo ""
echo "Tabela pronta para o Relatório Técnico:"
echo ""
echo "| Serviço Gerenciado | Papel Arquitetural | Endpoint Público HTTPS (Cloud Run) |"
echo "|---|---|---|"
echo "| **frontend** | Interface Web (Nginx) | ${FRONTEND_URL} |"
echo "| **api-gateway** | API Gateway REST + JWT + Circuit Breaker | ${GATEWAY_URL} |"
echo "| **account-service** | Microsserviço gRPC de Contas | ${ACCOUNT_URL} |"
echo "| **pix-service** | Microsserviço gRPC de Pix e Histórico | ${PIX_URL} |"
echo "======================================================================"
