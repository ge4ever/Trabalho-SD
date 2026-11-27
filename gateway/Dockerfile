# ==============================================================================
# Multi-Stage Dockerfile - API Gateway REST (Flask + Gunicorn + gRPC Client)
# Contexto de build: raiz do repositório (docker build -f gateway/Dockerfile .)
# ==============================================================================

# --- Stage 1: Compilação dos stubs Protobuf e instalação enxuta de pacotes ---
FROM python:3.12-slim AS builder
WORKDIR /build

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Instala apenas as dependências de execução do Gateway no venv isolado
RUN pip install flask>=3.0.0 gunicorn>=22.0.0 grpcio>=1.64.0 protobuf>=5.26.0 PyJWT>=2.8.0

# Compila os contratos gRPC usando ambiente temporário fora do /opt/venv final
# (economiza ~65MB do compilador grpcio-tools na imagem de produção e acelera o Cold Start)
COPY proto/ ./proto/
RUN mkdir -p /build/grpc-generated && \
    python -m venv /tmp/protoc-env && \
    /tmp/protoc-env/bin/pip install grpcio-tools>=1.64.0 && \
    /tmp/protoc-env/bin/python -m grpc_tools.protoc \
        -I proto \
        --python_out=/build/grpc-generated \
        --grpc_python_out=/build/grpc-generated \
        proto/pix.proto

# --- Stage 2: Imagem final minimalista e segura ---
FROM python:3.12-slim AS runtime
LABEL org.opencontainers.image.title="banco-sd-gateway" \
      org.opencontainers.image.description="API Gateway REST com JWT, Retries e Circuit Breaker no Cloud Run"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PORT=8080

WORKDIR /app

RUN groupadd -g 10001 appgroup && \
    useradd -u 10001 -g appgroup -s /sbin/nologin -M appuser

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /build/grpc-generated ./grpc-generated
COPY common/ ./common/
COPY gateway/ ./gateway/

RUN chown -R appuser:appgroup /app
USER appuser

EXPOSE 8080

# Gunicorn com múltiplos threads para alta concorrência e rápido Cold Start no Cloud Run
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:${PORT:-8080} --workers 2 --threads 4 --timeout 30 gateway.server:app"]
