from concurrent import futures
import os
import signal
import sys
import threading
import time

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
from common.security import hash_password, verify_password
from database.db import get_db


def _account_db():
    return get_db("account")


class AccountServicer(pix_pb2_grpc.AccountServiceServicer):
    """Microsserviço gRPC responsável exclusivamente pelo domínio de Contas e Credenciais."""

    def ConsultarConta(self, request, context):
        chave = request.chave_pix.strip()
        print(f"[ACCOUNT-SERVICE] Consulta de saldo para: '{chave}'", flush=True)

        conta = _account_db().query_one(
            "SELECT titular, saldo FROM contas WHERE chave_pix = %s;",
            (chave,),
        )
        if conta:
            return pix_pb2.SaldoResponse(
                sucesso=True,
                titular=conta["titular"],
                saldo=float(conta["saldo"]),
                mensagem="Conta localizada com sucesso.",
            )

        return pix_pb2.SaldoResponse(
            sucesso=False,
            titular="",
            saldo=0.0,
            mensagem="Chave Pix não encontrada.",
        )

    def Autenticar(self, request, context):
        chave = request.chave_pix.strip()
        senha = request.senha
        print(f"[ACCOUNT-SERVICE] Tentativa de autenticação para: '{chave}'", flush=True)

        db_conn = _account_db()
        conta = db_conn.query_one(
            "SELECT id, titular, senha FROM contas WHERE chave_pix = %s;",
            (chave,),
        )
        if conta:
            valido, precisa_hash = verify_password(conta["senha"], senha)
            if valido:
                if precisa_hash:
                    db_conn.execute(
                        "UPDATE contas SET senha = %s WHERE id = %s;",
                        (hash_password(senha), conta["id"]),
                    )
                    print(
                        f"[ACCOUNT-SERVICE][SECURITY] Senha de '{chave}' migrada automaticamente para PBKDF2-SHA256.",
                        flush=True,
                    )
                return pix_pb2.AuthResponse(
                    sucesso=True,
                    titular=conta["titular"],
                    mensagem="Autenticação realizada com sucesso.",
                )

        return pix_pb2.AuthResponse(
            sucesso=False,
            titular="",
            mensagem="Credenciais inválidas para a chave informada.",
        )

    def DebitarConta(self, request, context):
        chave = request.chave_pix.strip()
        valor = float(request.valor)
        print(f"[ACCOUNT-SERVICE] Débito solicitado: '{chave}' - R$ {valor:.2f}", flush=True)

        db_conn = _account_db()
        conta = db_conn.query_one("SELECT saldo FROM contas WHERE chave_pix = %s;", (chave,))
        if not conta:
            return pix_pb2.MovimentacaoResponse(
                sucesso=False,
                saldo_atual=0.0,
                mensagem="Conta de origem não encontrada.",
            )

        saldo_atual = float(conta["saldo"])
        if saldo_atual < valor:
            return pix_pb2.MovimentacaoResponse(
                sucesso=False,
                saldo_atual=saldo_atual,
                mensagem="Saldo insuficiente para a operação.",
            )

        linhas_afetadas = db_conn.execute(
            "UPDATE contas SET saldo = saldo - %s WHERE chave_pix = %s AND saldo >= %s;",
            (valor, chave, valor),
        )

        if linhas_afetadas > 0:
            novo_saldo = float(
                db_conn.query_one("SELECT saldo FROM contas WHERE chave_pix = %s;", (chave,))["saldo"]
            )
            return pix_pb2.MovimentacaoResponse(
                sucesso=True,
                saldo_atual=novo_saldo,
                mensagem="Débito efetuado com sucesso.",
            )

        return pix_pb2.MovimentacaoResponse(
            sucesso=False,
            saldo_atual=saldo_atual,
            mensagem="Erro ao debitar valor da conta.",
        )

    def CreditarConta(self, request, context):
        chave = request.chave_pix.strip()
        valor = float(request.valor)
        print(f"[ACCOUNT-SERVICE] Crédito solicitado: '{chave}' + R$ {valor:.2f}", flush=True)

        db_conn = _account_db()
        conta = db_conn.query_one("SELECT saldo FROM contas WHERE chave_pix = %s;", (chave,))
        if not conta:
            return pix_pb2.MovimentacaoResponse(
                sucesso=False,
                saldo_atual=0.0,
                mensagem="Conta de destino não encontrada.",
            )

        db_conn.execute(
            "UPDATE contas SET saldo = saldo + %s WHERE chave_pix = %s;",
            (valor, chave),
        )

        novo_saldo = float(
            db_conn.query_one("SELECT saldo FROM contas WHERE chave_pix = %s;", (chave,))["saldo"]
        )
        return pix_pb2.MovimentacaoResponse(
            sucesso=True,
            saldo_atual=novo_saldo,
            mensagem="Crédito efetuado com sucesso.",
        )


def _warmup_database() -> None:
    try:
        db_conn = _account_db()
        print(
            f"[ACCOUNT-SERVICE] Schema 'account_svc' pronto (driver={db_conn.driver.upper()}).",
            flush=True,
        )
    except Exception as exc:
        print(f"[ACCOUNT-SERVICE ERRO] Falha ao aquecer conexão com banco: {exc}", flush=True)


def serve() -> None:
    porta = int(os.getenv("PORT", os.getenv("ACCOUNT_SERVICE_PORT", "50052")))
    max_workers = int(os.getenv("GRPC_MAX_WORKERS", "10"))
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=max_workers))
    pix_pb2_grpc.add_AccountServiceServicer_to_server(AccountServicer(), server)

    bound_port = server.add_insecure_port(f"0.0.0.0:{porta}")
    if bound_port == 0:
        raise RuntimeError(f"[ERRO CRÍTICO] Falha ao abrir porta {porta} no AccountService.")

    server.start()
    boot_ms = round((time.monotonic() - BOOT_START) * 1000, 1)
    print("=" * 70, flush=True)
    print(
        f"[COLD-START][ACCOUNT-SERVICE] Instância serverless iniciada em {boot_ms}ms "
        f"(porta gRPC/HTTP2={bound_port})",
        flush=True,
    )
    print("=" * 70, flush=True)

    threading.Thread(target=_warmup_database, daemon=True).start()

    def _graceful_shutdown(signum, _frame):
        print(f"[ACCOUNT-SERVICE] Sinal {signum} recebido. Encerrando graciosamente...", flush=True)
        server.stop(grace=5)

    signal.signal(signal.SIGTERM, _graceful_shutdown)
    signal.signal(signal.SIGINT, _graceful_shutdown)

    server.wait_for_termination()


if __name__ == "__main__":
    serve()
