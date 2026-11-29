# Etapa Final — Sistema Distribuído Pix Serverless em Serviços Gerenciados (GCP)

#### Participantes
- Geovana Ribeiro Araújo Espinosa — `202405104`
- Dennis Lucas Gonçalves — `202400839`
- Vitor Vittorete Serafim de Pina — `202405128`

---

## 1. Visão Geral do Projeto

Sistema distribuído de contas e transferências instantâneas no modelo **Pix**, evoluído de uma infraestrutura clássica baseada em máquinas virtuais (Compute Engine) para uma **arquitetura 100% gerenciada e serverless no Google Cloud Platform (GCP)**.

Todos os componentes da aplicação são empacotados em **imagens Docker otimizadas (*multi-stage build*)**, versionadas no **Google Artifact Registry**, executadas sob demanda (*scale-to-zero*) no **Google Cloud Run** com endpoints HTTPS gerenciados e integradas ao banco relacional gerenciado **Google Cloud SQL (PostgreSQL)** sem uso de dados simulados (*mocks*).

---

## 2. Arquitetura em Nuvem (100% Serviços Gerenciados — Zero VMs)

```text
                           USUÁRIO (Navegador Web)
                                      |
                                      | HTTPS (TLS 443)
                                      v
                    +-----------------------------------+
                    |           FRONTEND WEB            |
                    |   Cloud Run (Nginx 1.27 Alpine)   |
                    +-----------------------------------+
                                      |
                                      | REST HTTP/JSON + Bearer JWT (HTTPS)
                                      v
                    +-----------------------------------+
                    |            API GATEWAY            |
                    |  Cloud Run (Flask + Gunicorn)     |
                    |  - Autenticação & Autorização JWT |
                    |  - Retries + Exponential Backoff  |
                    |  - Circuit Breaker (Fail-Fast)    |
                    +-----------------------------------+
                       |                             |
     gRPC HTTP/2 + TLS |                             | gRPC HTTP/2 + TLS
     (:443 --use-http2)|                             | (:443 --use-http2)
                       v                             v
         +---------------------------+   +---------------------------+
         |      AccountService       |   |        PixService         |
         |    Cloud Run (Python)     |<--|    Cloud Run (Python)     |
         |                           |   |                           |
         | - Autenticar (PBKDF2)     |   | - Orquestrar Pix          |
         | - Consultar Saldo         |   | - Retries + CircuitBreaker|
         | - Debitar / Creditar      |   | - Estorno Automático Saga |
         +---------------------------+   +---------------------------+
                       |                             |
                       | Unix Socket / Cloud SQL     | Unix Socket / Cloud SQL
                       v                             v
         +---------------------------+   +---------------------------+
         |   Cloud SQL (PostgreSQL)  |   |   Cloud SQL (PostgreSQL)  |
         |   Schema: account_svc     |   |   Schema: pix_svc         |
         |   Tabela: contas          |   |   Tabela: transacoes      |
         +---------------------------+   +---------------------------+
```

### Tabela de Serviços Gerenciados e Responsabilidades

| Serviço no GCP | Tecnologia / Imagem Base | Protocolo | Responsabilidade | Endpoint Público HTTPS |
|---|---|---|---|---|
| **`frontend`** | `nginx:1.27-alpine` (~21 MB) | HTTPS | Interface Web Mobile-First / Desktop com injeção dinâmica da URL do Gateway | https://frontend-cl76lbi6ma-uc.a.run.app |
| **`api-gateway`** | `python:3.12-slim` + Gunicorn (~58 MB) | HTTPS (REST/JSON) | Borda única: validação (`400`), autenticação JWT (`401`), controle de titularidade (`403`), tradução REST → gRPC e Circuit Breaker (`503`) | https://api-gateway-cl76lbi6ma-uc.a.run.app |
| **`account-service`** | `python:3.12-slim` + gRPC (~60 MB) | gRPC sobre HTTP/2 TLS | Domínio exclusivo de contas e credenciais (`PBKDF2-HMAC-SHA256`) no schema `account_svc` | https://account-service-cl76lbi6ma-uc.a.run.app |
| **`pix-service`** | `python:3.12-slim` + gRPC (~60 MB) | gRPC sobre HTTP/2 TLS | Regras de transferência Pix, histórico no schema `pix_svc`, *retries* e *Saga* compensatória | https://pix-service-cl76lbi6ma-uc.a.run.app |
| **Cloud SQL** | PostgreSQL Gerenciado | Unix Socket / TCP | Persistência relacional real em nuvem com isolamento por schema (`account_svc` e `pix_svc`) | Gerenciado internamente |
| **Artifact Registry** | Repositório Docker (`banco-sd-repo`) | OCI / Docker | Armazenamento e versionamento privado das 4 imagens *multi-stage* | Gerenciado internamente |

---

## 3. Segurança, Qualidade Arquitetural e Resiliência

### Segurança e Isolamento de Domínio
- **Autorização por Titularidade no JWT (`403 Forbidden`)**: a conta de origem nas transferências e consultas de saldo/histórico é vinculada estritamente à claim `sub` do token JWT autenticado, impedindo que um usuário comum consulte ou debite contas de terceiros.
- **Senhas Criptografadas (`PBKDF2-HMAC-SHA256`)**: armazenamento com `260.000` iterações e *salt* aleatório de 16 bytes (`common/security.py`), sem senhas em texto puro no banco.
- **Zero Configurações Fixas no Código**: IPs, URLs de serviços, credenciais do Cloud SQL e `JWT_SECRET` são injetados exclusivamente por variáveis de ambiente no painel do Cloud Run.
- **Isolamento de Dados por Microsserviço**: o `AccountService` acessa apenas `account_svc.contas` e o `PixService` acessa apenas `pix_svc.transacoes` (`database/migrations/`).

### Mecanismos de Resiliência e Tolerância a Falhas (`common/grpc_resilience.py`)
1. **Retries Automáticos com *Exponential Backoff + Full Jitter***:
   - Falhas transitórias de comunicação gRPC (`UNAVAILABLE`, `DEADLINE_EXCEEDED`, `RESOURCE_EXHAUSTED`, `ABORTED`) disparam até 3 tentativas automáticas com espera exponencial (`350ms`, `700ms`, `1400ms` + *jitter*).
   - Absorve de forma transparente **Cold Starts** em cascata quando instâncias do Cloud Run escalam de `0 -> 1` sob demanda.
2. **Circuit Breaker (`CLOSED` → `OPEN` → `HALF_OPEN`)**:
   - Caso um microsserviço sofra queda contínua, após atingir o limiar de falhas (`CB_FAILURE_THRESHOLD=3`), o circuito abre (`OPEN`) e o Gateway passa a responder imediatamente (*fail-fast*) com HTTP `503 Service Unavailable`, preservando recursos.
   - Após a janela de recuperação (`CB_RECOVERY_TIMEOUT_SEC=15s`), entra em `HALF_OPEN`, testa o microsserviço automaticamente e fecha o circuito (`CLOSED`) assim que ele volta a operar.
   - Inspeção em tempo real via `GET /resilience/status` e `GET /health`.
3. **Saga Compensatória (Estorno Automático)**:
   - Se o débito na conta de origem for concluído no `AccountService`, mas ocorrer falha na etapa de crédito ao destinatário, o `PixService` executa automaticamente o estorno compensatório creditando de volta a origem.
4. **Otimização de *Cold Start* Serverless**:
   - Dockerfiles *multi-stage* que compilam os stubs Protobuf em estágio descartável (removendo ~65 MB do pacote `grpcio-tools` da imagem final), execução com usuário não-root, inicialização assíncrona do banco e flag `--cpu-boost` habilitada no Cloud Run.

---

## 4. Estrutura do Repositório

```text
Trabalho-SD/
├── account-service/          # Microsserviço gRPC de Contas + Dockerfile multi-stage
├── pix-service/              # Microsserviço gRPC de Pix + Dockerfile multi-stage
├── gateway/                  # API Gateway Flask modularizado + Dockerfile multi-stage
│   ├── auth.py               # Middleware JWT e validação de titularidade (401 / 403)
│   ├── config.py             # Leitura centralizada de variáveis de ambiente
│   ├── grpc_clients.py       # Clientes gRPC protegidos por Retry e Circuit Breaker
│   ├── routes/               # Blueprints REST (auth_routes.py e pix_routes.py)
│   └── server.py             # Application Factory (Gunicorn / Flask)
├── frontend/                 # Frontend Web desacoplado (Nginx Alpine + Dockerfile)
├── common/                   # Resiliência gRPC (Retry/Circuit Breaker/TLS) e Hash PBKDF2
├── database/                 # Driver PostgreSQL/Cloud SQL e scripts SQL de migração
│   └── migrations/           # 001_account_schema.sql e 002_pix_schema.sql
├── proto/pix.proto           # Contrato Protocol Buffers v3
├── scripts/                  # Automação GCP (Artifact Registry, Cloud Run e remoção de VMs)
├── tests/test_flow.py        # Suíte de 14 testes automatizados (segurança e resiliência)
└── docker-compose.yml        # Orquestração local completa em containers
```

---

## 5. Como Implantar no Google Cloud Platform (GCP)

Todo o processo pode ser executado diretamente pelo **Google Cloud Shell** no navegador (que já possui `gcloud` e `docker` pré-configurados):

### Passo 1: Preparar o Cloud SQL (PostgreSQL)
1. Certifique-se de possuir uma instância PostgreSQL ativa no **Cloud SQL** com:
   - Banco de dados criado: `banco_sd`
   - Usuário configurado: `sd_user` (anote a senha definida)
2. Na página **Visão geral** da instância no Cloud SQL, copie o **Nome da conexão da instância** (`INSTANCE_CONNECTION_NAME`, no formato `projeto:regiao:instancia`).
   *(Os schemas `account_svc` e `pix_svc`, tabelas e contas iniciais com hash são criados automaticamente na subida dos serviços ou via `python database/migrate.py`).*

### Passo 2: Clonar o Repositório e Definir Variáveis no Cloud Shell
```bash
git clone https://github.com/ge4ever/Trabalho-SD.git
cd Trabalho-SD

export PROJECT_ID="$(gcloud config get-value project)"
export REGION="us-central1"
export INSTANCE_CONNECTION_NAME="SEU_PROJETO:us-central1:SUA_INSTANCIA_SQL"
export DB_NAME="banco_sd"
export DB_USER="sd_user"
export DB_PASSWORD="SUA_SENHA_DO_BANCO"
export JWT_SECRET="$(openssl rand -hex 32)"
```

### Passo 3: Desligar / Excluir VMs Clássicas do Compute Engine
Garante que 100% da infraestrutura opere de forma serverless gerenciada:
```bash
./scripts/decommission_vms.sh
```

### Passo 4: Build Multi-Stage e Push para o Artifact Registry
Cria o repositório `banco-sd-repo` e publica as 4 imagens otimizadas (`account-service`, `pix-service`, `api-gateway` e `frontend`):
```bash
./scripts/build_and_push.sh
```

### Passo 5: Deploy Automatizado no Google Cloud Run
Implanta os 4 serviços com `--min-instances=0` (*scale-to-zero*), `--cpu-boost` (aceleração de *Cold Start*), `--use-http2` nos microsserviços gRPC, conector nativo do Cloud SQL e variáveis de ambiente configuradas:
```bash
./scripts/deploy_cloud_run.sh
```
Ao final, o script exibirá no terminal a **tabela pronta com os 4 links públicos HTTPS** gerados pelo Cloud Run.

---

## 6. Como Executar Localmente (Desenvolvimento e Testes)

### Opção A: Via Docker Compose (5 Containers)
```bash
docker compose up -d --build
```
- **Frontend Web:** `http://localhost:3000`
- **API Gateway / Circuit Breakers:** `http://localhost:50051/resilience/status`
- **Encerrar e limpar tudo:**
  ```bash
  docker compose down --volumes --rmi local
  ```

### Credenciais Iniciais para Teste
| Perfil | Chave Pix | Senha | Permissão |
|---|---|---|---|
| Usuário Comum | `alice@pix.local` | `123456` | Acesso restrito apenas à própria conta |
| Usuário Comum | `bob@pix.local` | `123456` | Acesso restrito apenas à própria conta |
| Administrador | `admin@pix.local` | `admin123` | Supervisão e auditoria entre contas |

### Opção B: Suíte de Testes Automatizados (`pytest`)
Valida autenticação JWT (`401`), bloqueio de acesso a contas de terceiros (`403`), hash PBKDF2, validações (`400`), persistência (`201`), recuperação automática de *Cold Start* (*Retries*) e abertura/fechamento do *Circuit Breaker* (`503`):
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -v tests/test_flow.py
```

---

## 7. Roteiro Rápido para Demonstração em Sala (Cloud Logging + Resiliência)

1. **Comprovação Zero VMs**: no Console do GCP, abrir **Compute Engine > Instâncias de VM** demonstrando lista vazia/desativada.
2. **Demonstração de *Cold Start* (`min-instances=0`)**:
   - Mostrar no painel do **Cloud Run** que os serviços iniciam com `0` instâncias ativas em repouso.
   - Acessar a URL HTTPS do `frontend` e realizar login; exibir no **Cloud Logging** o registro `[COLD-START]` com o tempo de subida em milissegundos e, nas chamadas seguintes, a resposta imediata (*warm start*).
3. **Fluxo Completo + Persistência em Nuvem**: realizar transferência Pix (`201 Created`) e validar o registro persistido no **Cloud SQL** e os logs distribuídos no **Cloud Logging**.
4. **Simulação de Queda de Microsserviço (Tolerância a Falhas)**:
   - No painel do Cloud Run do `api-gateway` (aba *Variáveis e segredos*), alterar temporariamente `PIX_SERVICE_HOST` para um endereço inativo (ex.: `https://pix-offline.run.app`) e implantar nova revisão.
   - Tentar realizar uma transferência no Frontend: observar no **Cloud Logging** as **3 tentativas automáticas com *exponential backoff*** (`[RESILIENCE][RETRY]`), o modal `503 Tolerância a Falhas Acionada` na tela e o estado **`OPEN`** em `/resilience/status`.
   - Restaurar a URL original do `PIX_SERVICE_HOST` no painel do Cloud Run e repetir a operação comprovando a autorrecuperação (`CLOSED` + `201 Created`).
