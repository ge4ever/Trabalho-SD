# ==============================================================================
# Multi-Stage Dockerfile - Frontend Web (Nginx Alpine Serverless para Cloud Run)
# Contexto de build: raiz do repositório (docker build -f frontend/Dockerfile .)
# ==============================================================================

FROM alpine:3.20 AS assets
WORKDIR /assets
COPY frontend/index.html ./index.html
COPY frontend/static ./static

FROM nginx:1.27-alpine AS runtime
LABEL org.opencontainers.image.title="banco-sd-frontend" \
      org.opencontainers.image.description="Frontend Web Mobile-First servido via Nginx no Google Cloud Run"

# Prepara permissões para execução sem privilégios elevados e injeção dinâmica de config.js
COPY --from=assets /assets /usr/share/nginx/html
COPY frontend/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY frontend/entrypoint.sh /entrypoint.sh

RUN chmod +x /entrypoint.sh && \
    touch /usr/share/nginx/html/config.js && \
    chown -R nginx:nginx /usr/share/nginx/html /etc/nginx/conf.d /var/cache/nginx /var/log/nginx && \
    sed -i 's|pid .*nginx.pid;|pid /tmp/nginx.pid;|g' /etc/nginx/nginx.conf && \
    sed -i '/^user /d' /etc/nginx/nginx.conf

USER nginx
ENV PORT=8080 \
    API_GATEWAY_URL=""

EXPOSE 8080
STOPSIGNAL SIGQUIT

ENTRYPOINT ["/entrypoint.sh"]
