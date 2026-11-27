import os
import sqlite3
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from common.security import hash_password, is_password_hashed

try:
    import psycopg2
    PSYCOPG2_AVAILABLE = True
except ImportError:
    PSYCOPG2_AVAILABLE = False


DB_DIR = Path(__file__).resolve().parent
SQLITE_PATH = Path(os.getenv("SQLITE_PATH", str(DB_DIR / "banco_sd.db")))


def is_local_or_test_env() -> bool:
    return (
        os.getenv("LOCAL", "").strip().lower() in ("true", "1", "yes")
        or os.getenv("TESTING", "").strip().lower() in ("true", "1", "yes")
    )


def _build_pg_connect_kwargs(schema_search_path: str) -> Optional[dict]:
    """
    Constrói os parâmetros de conexão com o PostgreSQL (Google Cloud SQL) exclusivamente
    via variáveis de ambiente, suportando:
    1. DATABASE_URL (postgresql://user:pass@host:5432/dbname)
    2. INSTANCE_CONNECTION_NAME via Unix Socket nativo do Cloud Run (/cloudsql/proj:reg:inst)
    3. DB_HOST + DB_PORT + DB_NAME + DB_USER + DB_PASSWORD via TCP
    """
    database_url = os.getenv("DATABASE_URL", "").strip()
    instance_conn_name = os.getenv("INSTANCE_CONNECTION_NAME", "").strip()
    db_host = os.getenv("DB_HOST", "").strip()
    db_port = os.getenv("DB_PORT", "5432").strip()
    db_name = os.getenv("DB_NAME", "banco_sd").strip()
    db_user = os.getenv("DB_USER", "").strip()
    db_password = os.getenv("DB_PASSWORD", "").strip()

    options_flag = f"-c search_path={schema_search_path}"

    if database_url:
        parsed = urlparse(database_url)
        return {
            "host": parsed.hostname,
            "port": parsed.port or 5432,
            "dbname": (parsed.path or "/banco_sd").lstrip("/"),
            "user": parsed.username,
            "password": parsed.password,
            "connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "8")),
            "options": options_flag,
        }

    if instance_conn_name:
        socket_dir = os.getenv("DB_SOCKET_DIR", "/cloudsql").rstrip("/")
        unix_socket_path = f"{socket_dir}/{instance_conn_name}"
        if not db_user:
            raise RuntimeError(
                "Variável DB_USER obrigatória ao usar INSTANCE_CONNECTION_NAME no Cloud Run."
            )
        return {
            "host": unix_socket_path,
            "dbname": db_name,
            "user": db_user,
            "password": db_password,
            "options": options_flag,
        }

    if db_host:
        return {
            "host": db_host,
            "port": int(db_port) if db_port.isdigit() else 5432,
            "dbname": db_name,
            "user": db_user or "postgres",
            "password": db_password,
            "connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "8")),
            "options": options_flag,
        }

    return None


def _initial_seed_accounts() -> list[tuple[str, str, float, str]]:
    """Retorna contas iniciais reais com senhas armazenadas em hash PBKDF2-SHA256."""
    return [
        ("alice@pix.local", "Alice Silva", 1250.75, hash_password("123456")),
        ("bob@pix.local", "Bob Santos", 340.20, hash_password("123456")),
        ("admin@pix.local", "Administrador Geral", 99999.00, hash_password("admin123")),
    ]


class DatabaseConnection:
    """
    Gerenciador de conexão isolado por domínio de microsserviço:
    - service_role='account' -> Schema isolado 'account_svc' (apenas tabela 'contas')
    - service_role='pix'     -> Schema isolado 'pix_svc' (apenas tabela 'transacoes')
    - service_role='all'     -> Apenas para suíte de testes de integração
    """

    ROLE_SCHEMAS = {
        "account": "account_svc",
        "pix": "pix_svc",
        "all": "account_svc,pix_svc,public",
    }

    def __init__(self, service_role: str = "all"):
        if service_role not in self.ROLE_SCHEMAS:
            raise ValueError(f"service_role inválido: {service_role}")
        self.service_role = service_role
        self.schema_search_path = self.ROLE_SCHEMAS[service_role]
        self.driver: Optional[str] = None
        self._pg_kwargs: Optional[dict] = None
        self._detect_and_init_db()

    def _detect_and_init_db(self) -> None:
        local_mode = is_local_or_test_env()
        pg_kwargs = _build_pg_connect_kwargs(self.schema_search_path)

        if pg_kwargs is not None:
            if not PSYCOPG2_AVAILABLE:
                raise RuntimeError("psycopg2-binary não está instalado para conectar ao Cloud SQL.")
            try:
                # Na primeira conexão, criamos o schema antes de exigir search_path estrito
                bootstrap_kwargs = dict(pg_kwargs)
                bootstrap_kwargs.pop("options", None)
                conn = psycopg2.connect(**bootstrap_kwargs)
                conn.close()

                self.driver = "postgres"
                self._pg_kwargs = pg_kwargs
                target_desc = pg_kwargs.get("host")
                print(
                    f"[DATABASE][{self.service_role.upper()}] Conectado ao PostgreSQL/Cloud SQL "
                    f"({target_desc} / db={pg_kwargs.get('dbname')} / schema={self.schema_search_path})",
                    flush=True,
                )
                self._init_postgres()
                return
            except Exception as exc:
                if not local_mode:
                    raise RuntimeError(
                        f"[DATABASE ERRO CRÍTICO] Falha ao conectar ao banco gerenciado PostgreSQL/Cloud SQL: {exc}. "
                        "Em produção (Cloud Run), o uso de banco em nuvem é obrigatório (sem fallback local)."
                    ) from exc
                print(
                    f"[DATABASE AVISO] PostgreSQL indisponível em modo local ({exc}). "
                    f"Usando banco local de desenvolvimento em {SQLITE_PATH}.",
                    flush=True,
                )

        if not local_mode:
            raise RuntimeError(
                "[DATABASE ERRO CRÍTICO] Variáveis de conexão com o Cloud SQL não configuradas! "
                "Defina INSTANCE_CONNECTION_NAME (ou DB_HOST), DB_NAME, DB_USER e DB_PASSWORD no painel do Cloud Run."
            )

        self.driver = "sqlite"
        print(
            f"[DATABASE][{self.service_role.upper()}] Modo local/teste ativo com SQLite ({SQLITE_PATH})",
            flush=True,
        )
        self._init_sqlite()

    def _init_sqlite(self) -> None:
        SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(SQLITE_PATH)
        cursor = conn.cursor()

        if self.service_role in ("account", "all"):
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS contas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chave_pix TEXT UNIQUE NOT NULL,
                    titular TEXT NOT NULL,
                    saldo REAL NOT NULL DEFAULT 0.0,
                    senha TEXT NOT NULL,
                    criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cursor.executemany(
                """
                INSERT OR IGNORE INTO contas (chave_pix, titular, saldo, senha)
                VALUES (?, ?, ?, ?);
                """,
                _initial_seed_accounts(),
            )
            # Atualiza senhas legadas em texto puro caso o arquivo banco_sd.db já existisse
            cursor.execute("SELECT id, senha FROM contas;")
            for row_id, raw_pwd in cursor.fetchall():
                if raw_pwd and not is_password_hashed(raw_pwd):
                    cursor.execute(
                        "UPDATE contas SET senha = ? WHERE id = ?;",
                        (hash_password(raw_pwd), row_id),
                    )

        if self.service_role in ("pix", "all"):
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS transacoes (
                    id TEXT PRIMARY KEY,
                    chave_origem TEXT NOT NULL,
                    titular_origem TEXT NOT NULL,
                    chave_destino TEXT NOT NULL,
                    titular_destino TEXT NOT NULL,
                    valor REAL NOT NULL,
                    status TEXT NOT NULL,
                    mensagem TEXT,
                    data_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)

        conn.commit()
        conn.close()

    def _init_postgres(self) -> None:
        assert self._pg_kwargs is not None
        bootstrap_kwargs = dict(self._pg_kwargs)
        bootstrap_kwargs.pop("options", None)

        conn = psycopg2.connect(**bootstrap_kwargs)
        cursor = conn.cursor()
        try:
            if self.service_role in ("account", "all"):
                cursor.execute("CREATE SCHEMA IF NOT EXISTS account_svc;")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS account_svc.contas (
                        id SERIAL PRIMARY KEY,
                        chave_pix VARCHAR(120) UNIQUE NOT NULL,
                        titular VARCHAR(150) NOT NULL,
                        saldo NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
                        senha VARCHAR(255) NOT NULL,
                        criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                """)
                cursor.execute(
                    "ALTER TABLE account_svc.contas ALTER COLUMN senha TYPE VARCHAR(255);"
                )
                for chave, titular, saldo, pwd_hash in _initial_seed_accounts():
                    cursor.execute(
                        """
                        INSERT INTO account_svc.contas (chave_pix, titular, saldo, senha)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (chave_pix) DO NOTHING;
                        """,
                        (chave, titular, saldo, pwd_hash),
                    )
                # Garante que nenhuma senha legada permaneça em texto puro
                cursor.execute("SELECT id, senha FROM account_svc.contas;")
                for row_id, raw_pwd in cursor.fetchall():
                    if raw_pwd and not is_password_hashed(raw_pwd):
                        cursor.execute(
                            "UPDATE account_svc.contas SET senha = %s WHERE id = %s;",
                            (hash_password(raw_pwd), row_id),
                        )

            if self.service_role in ("pix", "all"):
                cursor.execute("CREATE SCHEMA IF NOT EXISTS pix_svc;")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS pix_svc.transacoes (
                        id VARCHAR(64) PRIMARY KEY,
                        chave_origem VARCHAR(120) NOT NULL,
                        titular_origem VARCHAR(150) NOT NULL,
                        chave_destino VARCHAR(120) NOT NULL,
                        titular_destino VARCHAR(150) NOT NULL,
                        valor NUMERIC(12, 2) NOT NULL,
                        status VARCHAR(30) NOT NULL,
                        mensagem TEXT,
                        data_hora TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                """)

            conn.commit()
        finally:
            cursor.close()
            conn.close()

    def _get_raw_conn(self):
        if self.driver == "postgres":
            assert self._pg_kwargs is not None
            return psycopg2.connect(**self._pg_kwargs)
        conn = sqlite3.connect(SQLITE_PATH)
        conn.row_factory = sqlite3.Row
        return conn

    def query_one(self, sql: str, params: tuple = ()):
        conn = self._get_raw_conn()
        try:
            if self.driver == "sqlite":
                sql = sql.replace("%s", "?")
            cursor = conn.cursor()
            cursor.execute(sql, params)
            row = cursor.fetchone()
            if row is None:
                return None
            if self.driver == "sqlite":
                return dict(row)
            desc = [d[0] for d in cursor.description]
            return dict(zip(desc, row))
        finally:
            conn.close()

    def query_all(self, sql: str, params: tuple = ()):
        conn = self._get_raw_conn()
        try:
            if self.driver == "sqlite":
                sql = sql.replace("%s", "?")
            cursor = conn.cursor()
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            if self.driver == "sqlite":
                return [dict(r) for r in rows]
            desc = [d[0] for d in cursor.description]
            return [dict(zip(desc, r)) for r in rows]
        finally:
            conn.close()

    def execute(self, sql: str, params: tuple = ()) -> int:
        conn = self._get_raw_conn()
        try:
            if self.driver == "sqlite":
                sql = sql.replace("%s", "?")
            cursor = conn.cursor()
            cursor.execute(sql, params)
            conn.commit()
            return cursor.rowcount
        finally:
            conn.close()


_instances: dict[str, DatabaseConnection] = {}


def get_db(service_role: str = "all") -> DatabaseConnection:
    """Obtém instância singleton de banco de dados escopada pelo papel do microsserviço."""
    if service_role not in _instances:
        _instances[service_role] = DatabaseConnection(service_role=service_role)
    return _instances[service_role]


class _LazyDefaultDb:
    """Proxy preguiçoso para retrocompatibilidade com testes (evita conectar no import)."""

    def __getattr__(self, item):
        return getattr(get_db("all"), item)


db = _LazyDefaultDb()
