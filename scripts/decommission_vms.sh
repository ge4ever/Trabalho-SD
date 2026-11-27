#!/usr/bin/env bash
# ==============================================================================
# Desativação / Exclusão Formal de VMs Clássicas (Compute Engine)
# Comprova que 100% da infraestrutura migrou para serviços gerenciados (Cloud Run)
# ==============================================================================
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"

echo "[*] Listando instâncias de VM (Compute Engine) no projeto '${PROJECT_ID}'..."
VMS="$(gcloud compute instances list --project="$PROJECT_ID" --format='csv[no-heading](name,zone,status)')"

if [ -z "$VMS" ]; then
  echo "[OK] Nenhuma VM clássica encontrada no Compute Engine! Infraestrutura 100% Serverless."
  exit 0
fi

echo "Instâncias encontradas:"
echo "$VMS"
echo ""
read -r -p "Deseja excluir permanentemente todas as VMs listadas acima? [s/N] " confirm
if [[ "$confirm" =~ ^[sSyY]$ ]]; then
  while IFS=',' read -r name zone _status; do
    echo " -> Excluindo VM '${name}' (${zone})..."
    gcloud compute instances delete "$name" --zone="$zone" --project="$PROJECT_ID" --quiet
  done <<< "$VMS"
  echo "[SUCESSO] Todas as VMs do Compute Engine foram removidas."
else
  echo "[*] Operação cancelada."
fi

echo "[*] Verificação final (gcloud compute instances list):"
gcloud compute instances list --project="$PROJECT_ID"
