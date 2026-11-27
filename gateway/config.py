import os

JWT_ALGORITHM = "HS256"
JWT_EXPIRATION_HOURS = int(os.getenv("JWT_EXPIRATION_HOURS", "24"))


def is_local_or_testing() -> bool:
    return (
        os.getenv("LOCAL", "").strip().lower() in ("1", "true", "yes")
        or os.getenv("TESTING", "").strip().lower() in ("1", "true", "yes")
    )


def get_jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET", "").strip()
    if secret:
        return secret
    if is_local_or_testing():
        return "dev-local-only-jwt-secret-trabalho-sd-ufg"
    raise RuntimeError(
        "Variável crítica JWT_SECRET não definida! "
        "Configure JWT_SECRET nas variáveis de ambiente do serviço no Google Cloud Run."
    )


def get_account_service_host() -> str:
    val = os.getenv("ACCOUNT_SERVICE_HOST", "").strip()
    if val:
        return val
    if is_local_or_testing():
        return "localhost:50052"
    raise RuntimeError(
        "Variável ACCOUNT_SERVICE_HOST não definida! "
        "Configure a URL do AccountService no painel do Cloud Run."
    )


def get_pix_service_host() -> str:
    val = os.getenv("PIX_SERVICE_HOST", "").strip()
    if val:
        return val
    if is_local_or_testing():
        return "localhost:50053"
    raise RuntimeError(
        "Variável PIX_SERVICE_HOST não definida! "
        "Configure a URL do PixService no painel do Cloud Run."
    )


def get_cors_origins() -> str:
    return os.getenv("CORS_ORIGINS", "*").strip() or "*"
