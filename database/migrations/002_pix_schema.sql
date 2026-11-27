-- =============================================================================
-- Migração 002: Schema exclusivo do microsserviço PixService (Cloud SQL)
-- Isolamento de dados por microsserviço (Database-per-Service / Schema Isolation)
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS pix_svc;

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

CREATE INDEX IF NOT EXISTS idx_transacoes_origem ON pix_svc.transacoes (chave_origem);
CREATE INDEX IF NOT EXISTS idx_transacoes_destino ON pix_svc.transacoes (chave_destino);
CREATE INDEX IF NOT EXISTS idx_transacoes_data_hora ON pix_svc.transacoes (data_hora DESC);
