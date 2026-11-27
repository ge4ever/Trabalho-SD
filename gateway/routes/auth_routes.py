import time
from flask import Blueprint, Response, jsonify, render_template, request
import grpc

import pix_pb2
from common.grpc_resilience import CircuitBreakerOpenError
from gateway.auth import issue_jwt_token
from gateway.grpc_clients import (
    account_breaker,
    build_unavailable_response,
    call_account_service,
    pix_breaker,
)

auth_bp = Blueprint("auth", __name__)
GATEWAY_BOOT_MONO = time.monotonic()


@auth_bp.route("/", methods=["GET"])
def index():
    return render_template("index.html")


@auth_bp.route("/config.js", methods=["GET"])
def runtime_frontend_config():
    return Response(
        'window.APP_CONFIG = { API_GATEWAY_URL: "" };\n',
        mimetype="application/javascript",
    )


@auth_bp.route("/health", methods=["GET"])
def health_check():
    uptime_sec = round(time.monotonic() - GATEWAY_BOOT_MONO, 2)
    return jsonify({
        "status": "UP",
        "servico": "api-gateway",
        "uptime_sec": uptime_sec,
        "circuit_breakers": {
            "account_service": account_breaker.snapshot(),
            "pix_service": pix_breaker.snapshot(),
        },
    }), 200


@auth_bp.route("/resilience/status", methods=["GET"])
def resilience_status():
    return jsonify({
        "sucesso": True,
        "mecanismos": [
            "Automatic Retry com Exponential Backoff + Jitter",
            "Circuit Breaker (CLOSED / OPEN / HALF_OPEN)",
            "Saga Compensatória (Estorno Automático no PixService)",
        ],
        "circuit_breakers": {
            "account_service": account_breaker.snapshot(),
            "pix_service": pix_breaker.snapshot(),
        },
    }), 200


@auth_bp.route("/resilience/reset", methods=["POST"])
def resilience_reset():
    account_breaker.reset()
    pix_breaker.reset()
    print("[RESILIENCE] Circuit Breakers redefinidos manualmente para CLOSED.", flush=True)
    return jsonify({
        "sucesso": True,
        "mensagem": "Circuit Breakers redefinidos para CLOSED.",
        "circuit_breakers": {
            "account_service": account_breaker.snapshot(),
            "pix_service": pix_breaker.snapshot(),
        },
    }), 200


@auth_bp.route("/auth/login", methods=["POST"])
def login():
    """Autentica o usuário no AccountService via gRPC (com retries) e emite JWT."""
    dados = request.get_json(silent=True)
    if not dados:
        return jsonify({
            "sucesso": False,
            "mensagem": "Corpo da requisição deve ser um JSON válido.",
        }), 400

    chave = (dados.get("chave_pix") or "").strip()
    senha = (dados.get("senha") or "").strip()

    if not chave:
        return jsonify({
            "sucesso": False,
            "mensagem": "O campo 'chave_pix' é obrigatório para autenticação.",
        }), 400

    if not senha:
        return jsonify({
            "sucesso": False,
            "mensagem": "O campo 'senha' é obrigatório para autenticação.",
        }), 400

    print(f"[GATEWAY][LOGIN] Autenticando '{chave}' via gRPC AccountService...", flush=True)
    try:
        auth_resp, meta = call_account_service(
            "Autenticar",
            lambda stub, timeout: stub.Autenticar(
                pix_pb2.AuthRequest(chave_pix=chave, senha=senha),
                timeout=timeout,
            ),
        )

        if not auth_resp.sucesso:
            print(f"[GATEWAY][LOGIN] Credenciais recusadas para '{chave}'.", flush=True)
            return jsonify({
                "sucesso": False,
                "mensagem": auth_resp.mensagem or "Credenciais inválidas para a chave informada.",
            }), 401

        is_admin = chave == "admin@pix.local"
        token = issue_jwt_token(chave_pix=chave, titular=auth_resp.titular, is_admin=is_admin)

        print(
            f"[GATEWAY][LOGIN] JWT emitido para '{chave}' "
            f"(admin={is_admin}, tentativas={meta['attempts']}, {meta['elapsed_ms']}ms)",
            flush=True,
        )
        return jsonify({
            "sucesso": True,
            "token": token,
            "chave_pix": chave,
            "titular": auth_resp.titular,
            "is_admin": is_admin,
            "resiliencia": meta,
            "mensagem": "Login efetuado com sucesso.",
        }), 200

    except (CircuitBreakerOpenError, grpc.RpcError, RuntimeError) as exc:
        return build_unavailable_response("AccountService", exc, account_breaker)
