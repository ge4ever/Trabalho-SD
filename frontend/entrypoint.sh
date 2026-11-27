#!/bin/sh
set -eu

export PORT="${PORT:-8080}"
export API_GATEWAY_URL="${API_GATEWAY_URL:-}"

# Injeta a URL pública HTTPS do API Gateway (definida nas variáveis de ambiente do Cloud Run)
cat <<EOF > /usr/share/nginx/html/config.js
window.APP_CONFIG = {
  API_GATEWAY_URL: "${API_GATEWAY_URL}"
};
EOF

envsubst '${PORT}' < /etc/nginx/templates/default.conf.template > /etc/nginx/conf.d/default.conf

echo "[COLD-START][FRONTEND] Nginx pronto na porta ${PORT} -> API_GATEWAY_URL='${API_GATEWAY_URL:-<mesma-origem>}'"
exec nginx -g "daemon off;"
