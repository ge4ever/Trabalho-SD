import os
import sys
from typing import Any, Callable
from flask import jsonify
import grpc

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
GRPC_DIR = os.path.join(ROOT_DIR, "grpc-generated")
if GRPC_DIR not in sys.path:
    sys.path.insert(0, GRPC_DIR)

import pix_pb2_grpc
from common.grpc_resilience import (
    CircuitBreaker,
    CircuitBreakerOpenError,
    call_grpc_with_retry,
)
from gateway.config import get_account_service_host, get_pix_service_host

account_breaker = CircuitBreaker("AccountService")
pix_breaker = CircuitBreaker("PixService")


def call_account_service(operation: str, stub_call: Callable[[Any, float], Any], timeout_sec: float = 8.0):
    host = get_account_service_host()
    return call_grpc_with_retry(
        operation_name=f"AccountService.{operation}",
        raw_host=host,
        default_port=50052,
        rpc_callable=lambda channel, timeout: stub_call(pix_pb2_grpc.AccountServiceStub(channel), timeout),
        circuit_breaker=account_breaker,
        timeout_sec=timeout_sec,
    )


def call_pix_service(operation: str, stub_call: Callable[[Any, float], Any], timeout_sec: float = 10.0):
    host = get_pix_service_host()
    return call_grpc_with_retry(
        operation_name=f"PixService.{operation}",
        raw_host=host,
        default_port=50053,
        rpc_callable=lambda channel, timeout: stub_call(pix_pb2_grpc.PixServiceStub(channel), timeout),
        circuit_breaker=pix_breaker,
        timeout_sec=timeout_sec,
    )


def build_unavailable_response(service_label: str, exc: Exception, breaker: CircuitBreaker):
    """Formata resposta HTTP 503 estruturada demonstrando tolerância a falhas na borda."""
    cb_snapshot = breaker.snapshot()

    if isinstance(exc, CircuitBreakerOpenError):
        return jsonify({
            "sucesso": False,
            "erro_tipo": "CIRCUIT_BREAKER_OPEN",
            "servico_afetado": service_label,
            "mensagem": (
                f"Serviço '{service_label}' temporariamente protegido pelo Circuit Breaker (estado OPEN). "
                f"Nova sondagem automática em {exc.retry_after_sec:.1f}s."
            ),
            "resiliencia": cb_snapshot,
        }), 503

    if isinstance(exc, grpc.RpcError):
        code = exc.code().name if hasattr(exc, "code") else "UNAVAILABLE"
        details = exc.details() if hasattr(exc, "details") else str(exc)
        print(
            f"[GATEWAY][FALLBACK-503] Microsserviço '{service_label}' indisponível após retries: "
            f"status={code}, detalhes={details}",
            flush=True,
        )
        return jsonify({
            "sucesso": False,
            "erro_tipo": "UPSTREAM_UNAVAILABLE",
            "servico_afetado": service_label,
            "codigo_grpc": code,
            "mensagem": (
                f"O microsserviço '{service_label}' encontra-se temporariamente indisponível "
                f"após tentativas automáticas de reconexão ({code}). Tente novamente em instantes."
            ),
            "detalhes": details,
            "resiliencia": cb_snapshot,
        }), 503

    return jsonify({
        "sucesso": False,
        "erro_tipo": "GATEWAY_ERROR",
        "servico_afetado": service_label,
        "mensagem": f"Falha ao comunicar com '{service_label}': {exc}",
        "resiliencia": cb_snapshot,
    }), 503
