import os
import sys
import time
from flask import Flask

BOOT_START = time.monotonic()

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
GRPC_DIR = os.path.join(ROOT_DIR, "grpc-generated")
if GRPC_DIR not in sys.path:
    sys.path.insert(0, GRPC_DIR)

from gateway.config import (
    JWT_ALGORITHM,
    get_account_service_host,
    get_cors_origins,
    get_jwt_secret,
    get_pix_service_host,
    is_local_or_testing,
)
from gateway.routes.auth_routes import auth_bp
from gateway.routes.pix_routes import pix_bp


def create_app() -> Flask:
    flask_app = Flask(
        __name__,
        template_folder=os.path.join(os.path.dirname(__file__), "templates"),
        static_folder=os.path.join(os.path.dirname(__file__), "static"),
        static_url_path="/static",
    )

    @flask_app.after_request
    def add_cors_headers(response):
        response.headers["Access-Control-Allow-Origin"] = get_cors_origins()
        response.headers["Access-Control-Allow-Headers"] = "Content-Type,Authorization"
        response.headers["Access-Control-Allow-Methods"] = "GET,POST,OPTIONS"
        response.headers["Access-Control-Max-Age"] = "3600"
        return response

    flask_app.register_blueprint(auth_bp)
    flask_app.register_blueprint(pix_bp)

    boot_ms = round((time.monotonic() - BOOT_START) * 1000, 1)
    print(
        f"[COLD-START][API-GATEWAY] Aplicação Flask inicializada em {boot_ms}ms.",
        flush=True,
    )
    return flask_app


app = create_app()
# Exportado para retrocompatibilidade com suíte de testes local
JWT_SECRET = get_jwt_secret() if is_local_or_testing() else os.getenv("JWT_SECRET", "")


def serve() -> None:
    porta = int(os.getenv("PORT", "50051"))
    acc_host = get_account_service_host()
    pix_host = get_pix_service_host()
    print("=" * 70, flush=True)
    print(f"[*] API Gateway REST ATIVO na porta {porta}", flush=True)
    print(f"[*] -> AccountService alvo : {acc_host}", flush=True)
    print(f"[*] -> PixService alvo     : {pix_host}", flush=True)
    print("=" * 70, flush=True)
    app.run(host="0.0.0.0", port=porta)


if __name__ == "__main__":
    serve()
