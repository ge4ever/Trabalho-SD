# ==============================================================================
# Multi-Stage Dockerfile - AccountService (Microsserviço gRPC HTTP/2 + Cloud SQL)
# Contexto de build: raiz do repositório (docker build -f account-service/Dockerfile .)
# ==============================================================================

# --- Stage 1: Builder (Stubs Protobuf + Virtualenv enxuto) ---
FROM python:3.12-slim AS builder
WORKDIR /build

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

RUN pip install grpcio>=1.64.0 protobuf>=5.26.0 psycopg2-binary>=2.9.9

COPY proto/ ./proto/
RUN mkdir -p /build/grpc-generated && \
    python -m venv /tmp/protoc-env && \
    /tmp/protoc-env/bin/pip install grpcio-tools>=1.64.0 && \
    /tmp/protoc-env/bin/python -m grpc_tools.protoc \
        -I proto \
        --python_out=/build/grpc-generated \
        --grpc_python_out=/build/grpc-generated \
        proto/pix.proto

# --- Stage 2: Runtime minimalista ---
FROM python:3.12-slim AS runtime
LABEL org.opencontainers.image.title="banco-sd-account-service" \
      org.opencontainers.image.description="Microsserviço gRPC AccountService conectado ao Cloud SQL"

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
COPY database/ ./database/
COPY account-service/ ./account-service/

RUN chown -R appuser:appgroup /app
USER appuser

EXPOSE 8080

CMD ["python", "account-service/account_server.py"]
