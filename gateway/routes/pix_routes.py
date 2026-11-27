from flask import Blueprint, g, jsonify, request
import grpc

import pix_pb2
from common.grpc_resilience import CircuitBreakerOpenError
from gateway.auth import can_access_account, jwt_required
from gateway.grpc_clients import (
    account_breaker,
    build_unavailable_response,
    call_account_service,
    call_pix_service,
    pix_breaker,
)

pix_bp = Blueprint("pix", __name__)


@pix_bp.route("/pix/saldo", methods=["GET"])
@pix_bp.route("/pix/saldo/<chave_pix>", methods=["GET"])
@jwt_required
def consultar_saldo(chave_pix=None):
    """
    Consulta de saldo protegida por JWT e controle de titularidade:
    - Usuário comum só pode consultar o próprio saldo (extraído do token JWT).
    - Tentativa de consultar conta de terceiros retorna 403 Forbidden.
    """
    chave_token = g.usuario.get("sub", "").strip()
    chave_alvo = (chave_pix if chave_pix is not None else chave_token).strip()

    if not chave_alvo:
        return jsonify({
            "sucesso": False,
            "mensagem": "Chave Pix não identificada para consulta.",
        }), 400

    if not can_access_account(chave_alvo):
        print(
            f"[GATEWAY][SECURITY-403] Usuário '{chave_token}' tentou consultar saldo de '{chave_alvo}'!",
            flush=True,
        )
        return jsonify({
            "sucesso": False,
            "mensagem": "Acesso negado: você só tem permissão para consultar o saldo da sua própria conta.",
        }), 403

    print(f"[GATEWAY][SALDO] Consultando saldo de '{chave_alvo}' via AccountService...", flush=True)
    try:
        saldo_resp, meta = call_account_service(
            "ConsultarConta",
            lambda stub, timeout: stub.ConsultarConta(
                pix_pb2.SaldoRequest(chave_pix=chave_alvo),
                timeout=timeout,
            ),
        )
        status_code = 200 if saldo_resp.sucesso else 404
        return jsonify({
            "sucesso": saldo_resp.sucesso,
            "titular": saldo_resp.titular,
            "saldo": saldo_resp.saldo,
            "mensagem": saldo_resp.mensagem,
            "resiliencia": meta,
        }), status_code

    except (CircuitBreakerOpenError, grpc.RpcError, RuntimeError) as exc:
        return build_unavailable_response("AccountService", exc, account_breaker)


@pix_bp.route("/pix/transferir", methods=["POST"])
@jwt_required
def transferir_pix():
    """
    Orquestra transferência Pix via gRPC garantindo:
    - Conta de origem vinculada estritamente à identidade autenticada no JWT (403 se divergente).
    - Validação de payload (400 Bad Request).
    - Retries automáticos + Circuit Breaker com PixService (503 se indisponível).
    """
    dados = request.get_json(silent=True)
    if not dados:
        return jsonify({
            "sucesso": False,
            "mensagem": "Corpo da requisição deve ser um JSON válido.",
        }), 400

    chave_autenticada = g.usuario.get("sub", "").strip()
    chave_origem_informada = (dados.get("chave_origem") or "").strip()

    if chave_origem_informada and not can_access_account(chave_origem_informada):
        print(
            f"[GATEWAY][SECURITY-403] Bloqueada tentativa de '{chave_autenticada}' "
            f"debitar conta de terceiro ('{chave_origem_informada}')!",
            flush=True,
        )
        return jsonify({
            "sucesso": False,
            "mensagem": (
                "Operação não autorizada: um usuário autenticado não pode debitar "
                "valores da conta de outro titular."
            ),
        }), 403

    chave_origem = chave_origem_informada if g.usuario.get("is_admin") and chave_origem_informada else chave_autenticada
    chave_destino = (dados.get("chave_destino") or dados.get("chave_pix") or "").strip()
    valor_raw = dados.get("valor")
    descricao = (dados.get("descricao") or "Transferência Pix").strip()

    erros = []
    if not chave_origem:
        erros.append("Conta de origem não identificada no token JWT.")

    if not chave_destino:
        erros.append("Campo 'chave_destino' é obrigatório.")

    if chave_origem and chave_destino and chave_origem == chave_destino:
        erros.append("A chave de destino deve ser diferente da conta de origem.")

    valor = 0.0
    if valor_raw is None:
        erros.append("Campo 'valor' é obrigatório.")
    else:
        try:
            valor = float(valor_raw)
            if valor <= 0:
                erros.append("O campo 'valor' deve ser maior que zero (R$ 0,00).")
        except (ValueError, TypeError):
            erros.append("O campo 'valor' deve ser numérico.")

    if erros:
        return jsonify({
            "sucesso": False,
            "mensagem": "Dados inválidos para a transferência Pix.",
            "erros": erros,
        }), 400

    print(
        f"[GATEWAY][PIX] Solicitando transferência '{chave_origem}' -> '{chave_destino}' "
        f"(R$ {valor:.2f}) via PixService...",
        flush=True,
    )
    try:
        resp, meta = call_pix_service(
            "TransferirPix",
            lambda stub, timeout: stub.TransferirPix(
                pix_pb2.TransferenciaRequest(
                    chave_origem=chave_origem,
                    chave_destino=chave_destino,
                    valor=valor,
                    descricao=descricao,
                ),
                timeout=timeout,
            ),
            timeout_sec=10.0,
        )

        if resp.sucesso:
            print(
                f"[GATEWAY][PIX] Transferência concluída (TxID={resp.transacao_id}, "
                f"tentativas={meta['attempts']}, {meta['elapsed_ms']}ms)",
                flush=True,
            )
            return jsonify({
                "sucesso": True,
                "transacao_id": resp.transacao_id,
                "titular_origem": resp.titular_origem,
                "titular_destino": resp.titular_destino,
                "valor": resp.valor,
                "saldo": resp.saldo_remanescente,
                "mensagem": resp.mensagem,
                "data_hora": resp.data_hora,
                "resiliencia": meta,
            }), 201

        print(f"[GATEWAY][PIX] Transferência recusada: {resp.mensagem}", flush=True)
        return jsonify({
            "sucesso": False,
            "titular": resp.titular_origem,
            "saldo": resp.saldo_remanescente,
            "valor": resp.valor,
            "mensagem": resp.mensagem,
            "data_hora": resp.data_hora,
            "resiliencia": meta,
        }), 400

    except (CircuitBreakerOpenError, grpc.RpcError, RuntimeError) as exc:
        return build_unavailable_response("PixService", exc, pix_breaker)


@pix_bp.route("/pix/historico", methods=["GET"])
@pix_bp.route("/pix/historico/<chave_pix>", methods=["GET"])
@jwt_required
def listar_historico(chave_pix=None):
    """Consulta de histórico real persistido no Cloud SQL, restrito ao titular do JWT."""
    chave_token = g.usuario.get("sub", "").strip()
    chave_alvo = (chave_pix if chave_pix is not None else chave_token).strip()

    if not can_access_account(chave_alvo):
        return jsonify({
            "sucesso": False,
            "mensagem": "Acesso negado: você só pode visualizar o histórico da sua própria conta.",
        }), 403

    print(f"[GATEWAY][HISTÓRICO] Consultando histórico de '{chave_alvo}' via PixService...", flush=True)
    try:
        resp, meta = call_pix_service(
            "ListarHistorico",
            lambda stub, timeout: stub.ListarHistorico(
                pix_pb2.HistoricoRequest(chave_pix=chave_alvo),
                timeout=timeout,
            ),
        )

        transacoes = [
            {
                "id": t.id,
                "chave_origem": t.chave_origem,
                "titular_origem": t.titular_origem,
                "chave_destino": t.chave_destino,
                "titular_destino": t.titular_destino,
                "valor": t.valor,
                "status": t.status,
                "mensagem": t.mensagem,
                "data_hora": t.data_hora,
            }
            for t in resp.transacoes
        ]

        return jsonify({
            "sucesso": True,
            "chave_pix": chave_alvo,
            "total": len(transacoes),
            "transacoes": transacoes,
            "resiliencia": meta,
        }), 200

    except (CircuitBreakerOpenError, grpc.RpcError, RuntimeError) as exc:
        return build_unavailable_response("PixService", exc, pix_breaker)


@pix_bp.route("/pix/verificar", methods=["POST"])
@jwt_required
def verificar_pix():
    """Verifica disponibilidade para transferência na conta autenticada via PixService."""
    dados = request.get_json(silent=True)
    if not dados:
        return jsonify({
            "sucesso": False,
            "mensagem": "Corpo da requisição deve ser um JSON válido.",
        }), 400

    chave = (dados.get("chave_pix") or g.usuario.get("sub", "")).strip()
    valor_raw = dados.get("valor")

    if not can_access_account(chave):
        return jsonify({
            "sucesso": False,
            "mensagem": "Acesso negado para verificar saldo de outra conta.",
        }), 403

    if not chave or valor_raw is None:
        return jsonify({
            "sucesso": False,
            "mensagem": "Campos 'chave_pix' e 'valor' são obrigatórios.",
        }), 400

    try:
        valor = float(valor_raw)
    except (ValueError, TypeError):
        return jsonify({
            "sucesso": False,
            "mensagem": "O campo 'valor' deve ser numérico.",
        }), 400

    try:
        resp, meta = call_pix_service(
            "VerificarPix",
            lambda stub, timeout: stub.VerificarPix(
                pix_pb2.PixRequest(chave_pix=chave, valor=valor),
                timeout=timeout,
            ),
        )
        return jsonify({
            "sucesso": resp.sucesso,
            "titular": resp.titular,
            "saldo": resp.saldo,
            "valor": resp.valor,
            "mensagem": resp.mensagem,
            "resiliencia": meta,
        }), 200

    except (CircuitBreakerOpenError, grpc.RpcError, RuntimeError) as exc:
        return build_unavailable_response("PixService", exc, pix_breaker)
