-- =============================================================================
-- Migração 001: Schema exclusivo do microsserviço AccountService (Cloud SQL)
-- Isolamento de dados por microsserviço + Senhas com Hash PBKDF2-HMAC-SHA256
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS account_svc;

CREATE TABLE IF NOT EXISTS account_svc.contas (
    id SERIAL PRIMARY KEY,
    chave_pix VARCHAR(120) UNIQUE NOT NULL,
    titular VARCHAR(150) NOT NULL,
    saldo NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    senha VARCHAR(255) NOT NULL,
    criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_contas_chave_pix ON account_svc.contas (chave_pix);

-- Contas iniciais reais (senhas protegidas com PBKDF2-SHA256 + salt único)
INSERT INTO account_svc.contas (chave_pix, titular, saldo, senha) VALUES
('alice@pix.local', 'Alice Silva', 1250.75, 'pbkdf2:sha256:260000$15a93973f6b5a8bdcbfe4a471596fb18$656a2f92f84eeab4ae866e3812ce10f6e681b730c3ff36cb21f0221e3265df6d'),
('bob@pix.local', 'Bob Santos', 340.20, 'pbkdf2:sha256:260000$2a98a9636427c18076fd8d92347d08ba$84d09dff50f1841fbb5fd385657f9077f6307680c8db56c9ee59005a21de9079'),
('admin@pix.local', 'Administrador Geral', 99999.00, 'pbkdf2:sha256:260000$186222cdbeea500051a1f25703271676$981b580b552e04660490c4aaa5c7f83ea715ede945ab383cec6cf894fbaa7b48')
ON CONFLICT (chave_pix) DO NOTHING;
