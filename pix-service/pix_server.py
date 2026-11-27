from concurrent import futures
import datetime
import os
import signal
import sys
import threading
import time
import uuid

BOOT_START = time.monotonic()

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
GRPC_DIR = os.path.join(ROOT_DIR, "grpc-generated")
if GRPC_DIR not in sys.path:
    sys.path.insert(0, GRPC_DIR)

import grpc
import pix_pb2
import pix_pb2_grpc
from common.grpc_resilience import (
    CircuitBreaker,
    CircuitBreakerOpenError,
    call_grpc_with_retry,
    parse_grpc_target,
)
from database.db import get_db


def get_account_service_host() -> str:
    raw_val = os.getenv("ACCOUNT_SERVICE_HOST", "").strip()
    if raw_val:
        return raw_val
    if os.getenv("LOCAL", "").lower() in ("1", "true") or os.getenv("TESTING", "").lower() in ("1", "true"):
        return "localhost:50052"
    raise RuntimeError(
        "Variável ACCOUNT_SERVICE_HOST não definida para o PixService! "
        "Configure a URL do AccountService no painel do Cloud Run."
    )


account_cb = CircuitBreaker("AccountService")


def _pix_db():
    return get_db("pix")


def _call_account_rpc(operation_name: str, stub_fn):
    host = get_account_service_host()
    return call_grpc_with_retry(
        operation_name=operation_name,
        raw_host=host,
        default_port=50052,
        rpc_callable=lambda channel, timeout: stub_fn(pix_pb2_grpc.AccountServiceStub(channel), timeout),
        circuit_breaker=account_cb,
    )


class PixServicer(pix_pb2_grpc.PixServiceServicer):
    """Microsserviço gRPC responsável pela orquestração transacional Pix e histórico."""

    def TransferirPix(self, request, context):
        origem = request.chave_origem.strip()
        destino = request.chave_destino.strip()
        valor = float(request.valor)
        descricao = request.descricao or "Transferência Pix"
        now_str = datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S")

        print(
            f"[PIX-SERVICE] Iniciando Transferência: '{origem}' -> '{destino}' (R$ {valor:.2f})",
            flush=True,
        )

        if origem == destino:
            return pix_pb2.TransferenciaResponse(
                sucesso=False,
                valor=valor,
                mensagem="Chave de destino não pode ser igual à de origem.",
                data_hora=now_str,
            )

        if valor <= 0:
            return pix_pb2.TransferenciaResponse(
                sucesso=False,
                valor=valor,
                mensagem="O valor da transferência deve ser maior que zero.",
                data_hora=now_str,
            )

        try:
            # 1. Consulta conta de origem (com retry + circuit breaker)
            resp_origem, _ = _call_account_rpc(
                "AccountService.ConsultarConta(origem)",
                lambda stub, timeout: stub.ConsultarConta(
                    pix_pb2.SaldoRequest(chave_pix=origem), timeout=timeout
                ),
            )
            if not resp_origem.sucesso:
                return pix_pb2.TransferenciaResponse(
                    sucesso=False,
                    mensagem="Conta de origem não encontrada.",
                    data_hora=now_str,
                )

            # 2. Consulta conta de destino (com retry + circuit breaker)
            resp_destino, _ = _call_account_rpc(
                "AccountService.ConsultarConta(destino)",
                lambda stub, timeout: stub.ConsultarConta(
                    pix_pb2.SaldoRequest(chave_pix=destino), timeout=timeout
                ),
            )
            if not resp_destino.sucesso:
                return pix_pb2.TransferenciaResponse(
                    sucesso=False,
                    titular_origem=resp_origem.titular,
                    saldo_remanescente=resp_origem.saldo,
                    mensagem="Chave Pix de destino não encontrada.",
                    data_hora=now_str,
                )

            # 3. Valida saldo antes do débito
            if resp_origem.saldo < valor:
                return pix_pb2.TransferenciaResponse(
                    sucesso=False,
                    titular_origem=resp_origem.titular,
                    titular_destino=resp_destino.titular,
                    valor=valor,
                    saldo_remanescente=resp_origem.saldo,
                    mensagem="Pix não autorizado: saldo insuficiente.",
                    data_hora=now_str,
                )

            # 4. Efetua Débito na conta de origem
            resp_debito, _ = _call_account_rpc(
                "AccountService.DebitarConta",
                lambda stub, timeout: stub.DebitarConta(
                    pix_pb2.MovimentacaoRequest(chave_pix=origem, valor=valor),
                    timeout=timeout,
                ),
            )
            if not resp_debito.sucesso:
                return pix_pb2.TransferenciaResponse(
                    sucesso=False,
                    titular_origem=resp_origem.titular,
                    saldo_remanescente=resp_origem.saldo,
                    mensagem=resp_debito.mensagem,
                    data_hora=now_str,
                )

            # 5. Efetua Crédito na conta de destino com Saga Compensatória (Estorno) em caso de falha
            try:
                resp_credito, _ = _call_account_rpc(
                    "AccountService.CreditarConta",
                    lambda stub, timeout: stub.CreditarConta(
                        pix_pb2.MovimentacaoRequest(chave_pix=destino, valor=valor),
                        timeout=timeout,
                    ),
                )
            except Exception as credit_exc:
                print(
                    f"[RESILIENCE][SAGA-COMPENSATION] Falha de transporte no crédito ({credit_exc}). "
                    f"Executando estorno automático para '{origem}'...",
                    flush=True,
                )
                _call_account_rpc(
                    "AccountService.EstornoSaga",
                    lambda stub, timeout: stub.CreditarConta(
                        pix_pb2.MovimentacaoRequest(chave_pix=origem, valor=valor),
                        timeout=timeout,
                    ),
                )
                context.set_code(grpc.StatusCode.UNAVAILABLE)
                context.set_details("Falha ao creditar destinatário; débito estornado com segurança.")
                return pix_pb2.TransferenciaResponse()

            if not resp_credito.sucesso:
                print(
                    f"[RESILIENCE][SAGA-COMPENSATION] Crédito recusado para '{destino}'. "
                    f"Estornando R$ {valor:.2f} para '{origem}'...",
                    flush=True,
                )
                _call_account_rpc(
                    "AccountService.EstornoSaga",
                    lambda stub, timeout: stub.CreditarConta(
                        pix_pb2.MovimentacaoRequest(chave_pix=origem, valor=valor),
                        timeout=timeout,
                    ),
                )
                return pix_pb2.TransferenciaResponse(
                    sucesso=False,
                    titular_origem=resp_origem.titular,
                    saldo_remanescente=resp_origem.saldo,
                    mensagem="Falha ao creditar destinatário. Valor estornado integralmente.",
                    data_hora=now_str,
                )

            # 6. Registra a transação persistida no schema exclusivo pix_svc.transacoes
            transacao_id = str(uuid.uuid4())[:8].upper()
            now_dt = datetime.datetime.now()
            now_iso = now_dt.strftime("%Y-%m-%d %H:%M:%S")
            now_str = now_dt.strftime("%d/%m/%Y %H:%M:%S")

            _pix_db().execute(
                """
                INSERT INTO transacoes (
                    id, chave_origem, titular_origem, chave_destino, titular_destino,
                    valor, status, mensagem, data_hora
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (
                    transacao_id,
                    origem,
                    resp_origem.titular,
                    destino,
                    resp_destino.titular,
                    valor,
                    "CONCLUIDO",
                    descricao,
                    now_iso,
                ),
            )

            print(f"[PIX-SERVICE] Transação [{transacao_id}] persistida com sucesso!", flush=True)
            return pix_pb2.TransferenciaResponse(
                sucesso=True,
                transacao_id=transacao_id,
                titular_origem=resp_origem.titular,
                titular_destino=resp_destino.titular,
                valor=valor,
                saldo_remanescente=resp_debito.saldo_atual,
                mensagem="Transferência Pix realizada com sucesso.",
                data_hora=now_str,
            )

        except CircuitBreakerOpenError as cb_err:
            print(f"[PIX-SERVICE][CIRCUIT-OPEN] {cb_err}", flush=True)
            context.set_code(grpc.StatusCode.UNAVAILABLE)
            context.set_details(str(cb_err))
            return pix_pb2.TransferenciaResponse()

        except grpc.RpcError as rpc_err:
            code = rpc_err.code() if hasattr(rpc_err, "code") else grpc.StatusCode.UNAVAILABLE
            details = rpc_err.details() if hasattr(rpc_err, "details") else str(rpc_err)
            print(f"[PIX-SERVICE ERRO] Falha gRPC após retries com AccountService: {code} - {details}", flush=True)
            context.set_code(grpc.StatusCode.UNAVAILABLE)
            context.set_details(f"AccountService indisponível após retries automáticos: {details}")
            return pix_pb2.TransferenciaResponse()

    def ListarHistorico(self, request, context):
        chave = request.chave_pix.strip()
        rows = _pix_db().query_all(
            """
            SELECT id, chave_origem, titular_origem, chave_destino, titular_destino,
                   valor, status, mensagem, data_hora
            FROM transacoes
            WHERE chave_origem = %s OR chave_destino = %s
            ORDER BY data_hora DESC;
            """,
            (chave, chave),
        )

        itens = [
            pix_pb2.TransacaoItem(
                id=str(r["id"]),
                chave_origem=r["chave_origem"],
                titular_origem=r["titular_origem"],
                chave_destino=r["chave_destino"],
                titular_destino=r["titular_destino"],
                valor=float(r["valor"]),
                status=r["status"],
                mensagem=r["mensagem"] or "",
                data_hora=str(r["data_hora"]),
            )
            for r in rows
        ]
        return pix_pb2.HistoricoResponse(transacoes=itens)

    def VerificarPix(self, request, context):
        chave = request.chave_pix.strip()
        valor = float(request.valor)
        try:
            conta, _ = _call_account_rpc(
                "AccountService.ConsultarConta(verificar)",
                lambda stub, timeout: stub.ConsultarConta(
                    pix_pb2.SaldoRequest(chave_pix=chave), timeout=timeout
                ),
            )
            if not conta.sucesso:
                return pix_pb2.PixResponse(
                    sucesso=False,
                    titular="",
                    saldo=0.0,
                    valor=valor,
                    mensagem="Pix não autorizado: chave Pix não encontrada.",
                )

            if conta.saldo >= valor:
                return pix_pb2.PixResponse(
                    sucesso=True,
                    titular=conta.titular,
                    saldo=conta.saldo,
                    valor=valor,
                    mensagem="Pix autorizado.",
                )

            return pix_pb2.PixResponse(
                sucesso=False,
                titular=conta.titular,
                saldo=conta.saldo,
                valor=valor,
                mensagem="Pix não autorizado: saldo insuficiente.",
            )

        except (CircuitBreakerOpenError, grpc.RpcError) as exc:
            context.set_code(grpc.StatusCode.UNAVAILABLE)
            context.set_details(f"Falha ao comunicar com AccountService: {exc}")
            return pix_pb2.PixResponse()


def _warmup_database() -> None:
    try:
        db_conn = _pix_db()
        print(
            f"[PIX-SERVICE] Schema 'pix_svc' pronto (driver={db_conn.driver.upper()}).",
            flush=True,
        )
    except Exception as exc:
        print(f"[PIX-SERVICE ERRO] Falha ao aquecer conexão com banco: {exc}", flush=True)


def serve() -> None:
    porta = int(os.getenv("PORT", os.getenv("PIX_SERVICE_PORT", "50053")))
    max_workers = int(os.getenv("GRPC_MAX_WORKERS", "10"))
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=max_workers))
    pix_pb2_grpc.add_PixServiceServicer_to_server(PixServicer(), server)

    bound_port = server.add_insecure_port(f"0.0.0.0:{porta}")
    if bound_port == 0:
        raise RuntimeError(f"[ERRO CRÍTICO] Falha ao abrir porta {porta} no PixService.")

    server.start()
    boot_ms = round((time.monotonic() - BOOT_START) * 1000, 1)
    raw_acc = os.getenv("ACCOUNT_SERVICE_HOST", "localhost:50052")
    acc_target, acc_tls = parse_grpc_target(raw_acc, 50052)

    print("=" * 70, flush=True)
    print(
        f"[COLD-START][PIX-SERVICE] Instância serverless iniciada em {boot_ms}ms "
        f"(porta gRPC/HTTP2={bound_port})",
        flush=True,
    )
    print(f"[*] AccountService alvo: {acc_target} (TLS={acc_tls})", flush=True)
    print("=" * 70, flush=True)

    threading.Thread(target=_warmup_database, daemon=True).start()

    def _graceful_shutdown(signum, _frame):
        print(f"[PIX-SERVICE] Sinal {signum} recebido. Encerrando graciosamente...", flush=True)
        server.stop(grace=5)

    signal.signal(signal.SIGTERM, _graceful_shutdown)
    signal.signal(signal.SIGINT, _graceful_shutdown)

    server.wait_for_termination()


if __name__ == "__main__":
    serve()
