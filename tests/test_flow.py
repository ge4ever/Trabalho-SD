from concurrent import futures
import importlib.util
import os
import socket
import sys
import time
import grpc
import jwt
import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)
GRPC_DIR = os.path.join(ROOT_DIR, "grpc-generated")
if GRPC_DIR not in sys.path:
    sys.path.insert(0, GRPC_DIR)


TEST_PORTS = {"acc": 50052, "pix": 50053}
TEST_SQLITE_FILE = os.path.join(ROOT_DIR, "database", "test_banco_sd.db")

os.environ["TESTING"] = "1"
os.environ["LOCAL"] = "1"
os.environ.pop("DB_HOST", None)
os.environ.pop("DATABASE_URL", None)
os.environ.pop("INSTANCE_CONNECTION_NAME", None)
os.environ["SQLITE_PATH"] = TEST_SQLITE_FILE
os.environ["GRPC_MAX_ATTEMPTS"] = "3"
os.environ["GRPC_INITIAL_BACKOFF_MS"] = "40"
os.environ["GRPC_TIMEOUT_SEC"] = "1.5"
os.environ["CB_FAILURE_THRESHOLD"] = "2"
os.environ["CB_RECOVERY_TIMEOUT_SEC"] = "0.8"


def _load_module_from_path(module_name: str, file_path: str):
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


import pix_pb2_grpc
from common.grpc_resilience import CircuitBreaker, call_grpc_with_retry, parse_grpc_target
from common.security import is_password_hashed
from database.db import db
from gateway.grpc_clients import account_breaker, pix_breaker
from gateway.server import JWT_ALGORITHM, JWT_SECRET, app

account_mod = _load_module_from_path(
    "account_server_mod", os.path.join(ROOT_DIR, "account-service", "account_server.py")
)
pix_mod = _load_module_from_path(
    "pix_server_mod", os.path.join(ROOT_DIR, "pix-service", "pix_server.py")
)


@pytest.fixture(scope="session", autouse=True)
def grpc_microservices():
    """Inicia AccountService e PixService reais via gRPC para testes ponta a ponta."""
    acc_server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    pix_pb2_grpc.add_AccountServiceServicer_to_server(account_mod.AccountServicer(), acc_server)
    TEST_PORTS["acc"] = acc_server.add_insecure_port("127.0.0.1:0")
    acc_server.start()

    pix_server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    pix_pb2_grpc.add_PixServiceServicer_to_server(pix_mod.PixServicer(), pix_server)
    TEST_PORTS["pix"] = pix_server.add_insecure_port("127.0.0.1:0")
    pix_server.start()

    os.environ["ACCOUNT_SERVICE_HOST"] = f"127.0.0.1:{TEST_PORTS['acc']}"
    os.environ["PIX_SERVICE_HOST"] = f"127.0.0.1:{TEST_PORTS['pix']}"

    yield

    pix_server.stop(grace=0)
    acc_server.stop(grace=0)
    if os.path.exists(TEST_SQLITE_FILE):
        os.remove(TEST_SQLITE_FILE)


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def reset_state():
    """Restaura saldos iniciais e reseta os Circuit Breakers antes de cada teste."""
    os.environ["ACCOUNT_SERVICE_HOST"] = f"127.0.0.1:{TEST_PORTS['acc']}"
    os.environ["PIX_SERVICE_HOST"] = f"127.0.0.1:{TEST_PORTS['pix']}"
    account_breaker.reset()
    pix_breaker.reset()
    pix_mod.account_cb.reset()
    db.execute("UPDATE contas SET saldo = 1250.75 WHERE chave_pix = 'alice@pix.local';")
    db.execute("UPDATE contas SET saldo = 340.20 WHERE chave_pix = 'bob@pix.local';")
    db.execute("DELETE FROM transacoes WHERE mensagem = 'Teste Automatizado';")


def test_senhas_armazenadas_com_hash_pbkdf2():
    """Garante que nenhuma senha esteja em texto puro no banco de dados."""
    contas = db.query_all("SELECT chave_pix, senha FROM contas;")
    assert len(contas) >= 3
    for conta in contas:
        assert is_password_hashed(conta["senha"]), f"Senha em texto puro detectada para {conta['chave_pix']}"
        assert conta["senha"] not in ("123456", "admin123")


def test_401_unauthorized_sem_token(client):
    res = client.get("/pix/saldo/alice@pix.local")
    assert res.status_code == 401
    assert res.json["sucesso"] is False

    res2 = client.post("/pix/transferir", json={"chave_destino": "bob@pix.local", "valor": 50})
    assert res2.status_code == 401
    assert res2.json["sucesso"] is False


def test_401_unauthorized_token_invalido(client):
    headers = {"Authorization": "Bearer token-completamente-falso-12345"}
    res = client.get("/pix/saldo/alice@pix.local", headers=headers)
    assert res.status_code == 401
    assert "inválido" in res.json["mensagem"].lower()


def test_401_login_senha_incorreta(client):
    res = client.post("/auth/login", json={"chave_pix": "alice@pix.local", "senha": "senha_errada"})
    assert res.status_code == 401
    assert res.json["sucesso"] is False


def test_login_e_emissao_jwt(client):
    res = client.post("/auth/login", json={"chave_pix": "alice@pix.local", "senha": "123456"})
    assert res.status_code == 200
    data = res.json
    assert data["sucesso"] is True
    assert "token" in data
    assert data.get("is_admin") is False

    payload = jwt.decode(data["token"], JWT_SECRET, algorithms=[JWT_ALGORITHM])
    assert payload["sub"] == "alice@pix.local"
    assert payload["titular"] == "Alice Silva"


def test_403_bloqueia_debito_e_consulta_de_outra_conta(client):
    """Corrige vulnerabilidade apontada no feedback: usuário logado NÃO pode consultar nem debitar terceiros."""
    login_alice = client.post("/auth/login", json={"chave_pix": "alice@pix.local", "senha": "123456"})
    headers_alice = {"Authorization": f"Bearer {login_alice.json['token']}"}

    # 1. Alice tenta consultar saldo de Bob -> 403 Forbidden
    res_saldo_bob = client.get("/pix/saldo/bob@pix.local", headers=headers_alice)
    assert res_saldo_bob.status_code == 403

    # 2. Alice tenta consultar histórico de Bob -> 403 Forbidden
    res_hist_bob = client.get("/pix/historico/bob@pix.local", headers=headers_alice)
    assert res_hist_bob.status_code == 403

    # 3. Alice tenta transferir debitando da conta de Bob -> 403 Forbidden
    res_fraude = client.post(
        "/pix/transferir",
        json={
            "chave_origem": "bob@pix.local",
            "chave_destino": "alice@pix.local",
            "valor": 100.0,
        },
        headers=headers_alice,
    )
    assert res_fraude.status_code == 403
    saldo_bob = float(db.query_one("SELECT saldo FROM contas WHERE chave_pix = 'bob@pix.local';")["saldo"])
    assert saldo_bob == 340.20


def test_login_admin_pode_auditar_contas(client):
    res = client.post("/auth/login", json={"chave_pix": "admin@pix.local", "senha": "admin123"})
    assert res.status_code == 200
    headers_admin = {"Authorization": f"Bearer {res.json['token']}"}

    res_bob = client.get("/pix/saldo/bob@pix.local", headers=headers_admin)
    assert res_bob.status_code == 200
    assert float(res_bob.json["saldo"]) == 340.20


def test_400_bad_request_validacao_payload(client):
    login_res = client.post("/auth/login", json={"chave_pix": "alice@pix.local", "senha": "123456"})
    headers = {"Authorization": f"Bearer {login_res.json['token']}"}

    res1 = client.post("/pix/transferir", data="", content_type="application/json", headers=headers)
    assert res1.status_code == 400

    res2 = client.post("/pix/transferir", json={"valor": 100}, headers=headers)
    assert res2.status_code == 400
    assert "erros" in res2.json

    res3 = client.post("/pix/transferir", json={"chave_destino": "bob@pix.local", "valor": -50}, headers=headers)
    assert res3.status_code == 400

    res4 = client.post(
        "/pix/transferir",
        json={"chave_origem": "alice@pix.local", "chave_destino": "alice@pix.local", "valor": 50},
        headers=headers,
    )
    assert res4.status_code == 400


def test_consulta_saldo_proprio_grpc(client):
    login_res = client.post("/auth/login", json={"chave_pix": "alice@pix.local", "senha": "123456"})
    headers = {"Authorization": f"Bearer {login_res.json['token']}"}

    # Rota sem parâmetro usa identidade do JWT diretamente
    res = client.get("/pix/saldo", headers=headers)
    assert res.status_code == 200
    assert res.json["titular"] == "Alice Silva"
    assert float(res.json["saldo"]) == 1250.75


def test_transferencia_real_persistida_no_banco(client):
    login_res = client.post("/auth/login", json={"chave_pix": "alice@pix.local", "senha": "123456"})
    headers = {"Authorization": f"Bearer {login_res.json['token']}"}

    saldo_alice_antes = float(db.query_one("SELECT saldo FROM contas WHERE chave_pix = 'alice@pix.local';")["saldo"])
    saldo_bob_antes = float(db.query_one("SELECT saldo FROM contas WHERE chave_pix = 'bob@pix.local';")["saldo"])

    payload = {
        "chave_destino": "bob@pix.local",
        "valor": 50.75,
        "descricao": "Teste Automatizado",
    }
    res = client.post("/pix/transferir", json=payload, headers=headers)

    assert res.status_code == 201
    data = res.json
    assert data["sucesso"] is True
    tx_id = data["transacao_id"]

    saldo_alice_depois = float(db.query_one("SELECT saldo FROM contas WHERE chave_pix = 'alice@pix.local';")["saldo"])
    saldo_bob_depois = float(db.query_one("SELECT saldo FROM contas WHERE chave_pix = 'bob@pix.local';")["saldo"])
    assert round(saldo_alice_depois, 2) == round(saldo_alice_antes - 50.75, 2)
    assert round(saldo_bob_depois, 2) == round(saldo_bob_antes + 50.75, 2)

    tx_row = db.query_one("SELECT * FROM transacoes WHERE id = %s;", (tx_id,))
    assert tx_row is not None
    assert tx_row["status"] == "CONCLUIDO"


def test_transferencia_saldo_insuficiente(client):
    login_res = client.post("/auth/login", json={"chave_pix": "bob@pix.local", "senha": "123456"})
    headers = {"Authorization": f"Bearer {login_res.json['token']}"}

    res = client.post(
        "/pix/transferir",
        json={"chave_destino": "alice@pix.local", "valor": 99999.00},
        headers=headers,
    )
    assert res.status_code == 400
    assert "saldo insuficiente" in res.json["mensagem"].lower()


def test_parse_grpc_target_cloud_run_tls():
    """Valida detecção automática de HTTPS/TLS na porta 443 para URLs do Google Cloud Run."""
    target, use_tls = parse_grpc_target("https://pix-service-xyz123-uc.a.run.app", 50053)
    assert target == "pix-service-xyz123-uc.a.run.app:443"
    assert use_tls is True

    target_local, tls_local = parse_grpc_target("account-service:8080", 50052)
    assert target_local == "account-service:8080"
    assert tls_local is False


def test_resiliencia_retry_automatico_absorve_cold_start():
    """Comprova que falhas transitórias UNAVAILABLE (ex: Cold Start) são recuperadas por retry automático."""
    cb = CircuitBreaker("MockColdStartService", failure_threshold=3, recovery_timeout_sec=5.0)
    chamadas = {"count": 0}

    class FakeTransientRpcError(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.UNAVAILABLE

        def details(self):
            return "Container iniciando (Cold Start simulado)"

    def flaky_rpc(_channel, _timeout):
        chamadas["count"] += 1
        if chamadas["count"] < 3:
            raise FakeTransientRpcError()
        return {"ok": True}

    resp, meta = call_grpc_with_retry(
        operation_name="ColdStartTest",
        raw_host=f"127.0.0.1:{TEST_PORTS['acc']}",
        default_port=TEST_PORTS["acc"],
        rpc_callable=flaky_rpc,
        circuit_breaker=cb,
        max_attempts=3,
        initial_backoff_ms=20,
    )
    assert resp == {"ok": True}
    assert meta["attempts"] == 3
    assert cb.state == "CLOSED"
    assert cb.total_retries == 2


def test_resiliencia_queda_microsservico_circuit_breaker_e_recuperacao(client):
    """
    Simula queda completa do PixService:
    1. Gateway executa 3 tentativas com backoff e retorna 503 UPSTREAM_UNAVAILABLE.
    2. Após atingir o limiar (2 falhas), o Circuit Breaker ABRE e responde fail-fast (CIRCUIT_BREAKER_OPEN).
    3. Quando o PixService volta ao ar após o cooldown, o circuito fecha automaticamente (HALF_OPEN -> CLOSED).
    """
    login_res = client.post("/auth/login", json={"chave_pix": "alice@pix.local", "senha": "123456"})
    headers = {"Authorization": f"Bearer {login_res.json['token']}"}

    # Aponta PixService para uma porta inativa (simulando queda do microsserviço)
    os.environ["PIX_SERVICE_HOST"] = "127.0.0.1:59999"

    # 1ª requisição falha após 3 tentativas automáticas
    r1 = client.post("/pix/transferir", json={"chave_destino": "bob@pix.local", "valor": 10.0}, headers=headers)
    assert r1.status_code == 503
    assert r1.json["erro_tipo"] == "UPSTREAM_UNAVAILABLE"

    # 2ª requisição atinge CB_FAILURE_THRESHOLD=2 e abre o Circuit Breaker
    r2 = client.post("/pix/transferir", json={"chave_destino": "bob@pix.local", "valor": 10.0}, headers=headers)
    assert r2.status_code == 503
    assert pix_breaker.state == "OPEN"

    # 3ª requisição é bloqueada imediatamente em fail-fast pelo Circuit Breaker
    r3 = client.post("/pix/transferir", json={"chave_destino": "bob@pix.local", "valor": 10.0}, headers=headers)
    assert r3.status_code == 503
    assert r3.json["erro_tipo"] == "CIRCUIT_BREAKER_OPEN"

    # Restaura o endereço real do PixService e aguarda janela de HALF_OPEN (0.8s)
    os.environ["PIX_SERVICE_HOST"] = f"127.0.0.1:{TEST_PORTS['pix']}"
    time.sleep(0.9)

    # Nova transferência testa HALF_OPEN, recupera o circuito para CLOSED e conclui com 201!
    r_rec = client.post(
        "/pix/transferir",
        json={"chave_destino": "bob@pix.local", "valor": 10.0, "descricao": "Teste Automatizado"},
        headers=headers,
    )
    assert r_rec.status_code == 201
    assert pix_breaker.state == "CLOSED"
