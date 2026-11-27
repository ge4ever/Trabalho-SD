"""
Script utilitário de migração para o banco de dados Cloud SQL (PostgreSQL).
Executa a criação dos schemas isolados (account_svc e pix_svc), tabelas,
índices e atualização segura de hashes de senha.

Uso:
    DB_HOST=<IP_CLOUD_SQL> DB_NAME=banco_sd DB_USER=sd_user DB_PASSWORD=<SENHA> python database/migrate.py
"""
import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from database.db import get_db


def run_migrations() -> None:
    print("[MIGRATE] Iniciando migrações de banco de dados (AccountService + PixService)...")
    acc_db = get_db("account")
    pix_db = get_db("pix")
    contas = acc_db.query_all("SELECT chave_pix, titular, saldo FROM contas ORDER BY id;")
    print(f"[MIGRATE] Schema AccountService pronto ({acc_db.driver}). Contas ativas: {len(contas)}")
    for c in contas:
        print(f"  - {c['chave_pix']} ({c['titular']}): R$ {float(c['saldo']):.2f}")
    total_tx = pix_db.query_one("SELECT COUNT(*) AS total FROM transacoes;")
    print(f"[MIGRATE] Schema PixService pronto ({pix_db.driver}). Transações registradas: {total_tx['total']}")
    print("[MIGRATE] Migrações concluídas com sucesso!")


if __name__ == "__main__":
    run_migrations()
