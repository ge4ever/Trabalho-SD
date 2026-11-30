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
├── cloudbuild.yaml           # Pipeline paralelo do Google Cloud Build para as 4 imagens
└── docker-compose.yml        # Orquestração local completa em containers
```

---

## 5. Guia Completo para Implantar na Sua Própria Conta GCP (via Cloud Shell)

Se você é integrante do grupo ou colega com um ambiente parecido (conta estudantil `@discente.ufg.br`, instância Cloud SQL da etapa anterior possivelmente pausada e VMs antigas `vm1/vm2/vm3` criadas na Etapa 2), siga este passo a passo direto no **Google Cloud Shell** (sem instalar nada no seu PC):

### Passo 1: Abrir o Cloud Shell e Descobrir os Dados do Seu Projeto
1. Acesse https://console.cloud.google.com e selecione o seu projeto no topo da tela.
2. Clique no ícone **`>_`** (**Ativar o Cloud Shell**) no canto superior direito (clique em *Autorizar* se solicitado).
3. Rode este diagnóstico para ver o seu `PROJECT_ID`, o nome/status da sua instância Cloud SQL e as VMs existentes:

```bash
export PROJECT_ID="$(gcloud config get-value project)"
echo "Meu PROJECT_ID: $PROJECT_ID"

gcloud sql instances list --format="table(name,region,databaseVersion,state,connectionName)"
gcloud compute instances list
```

---

### Passo 2: Excluir as VMs Antigas da Etapa 2 (Obrigatório na Avaliação)
O trabalho exige que **nenhuma VM clássica (Compute Engine)** permaneça ativa (além de economizar créditos de disco):

```bash
# Exemplo caso suas VMs se chamem vm1, vm2, vm3 na zona us-central1-a (ajuste se a zona for outra):
gcloud compute instances delete vm1 vm2 vm3 --zone=us-central1-a --quiet
```
*(Ou execute `./scripts/decommission_vms.sh` após clonar o repositório no Passo 4, que detecta a zona e exclui qualquer VM automaticamente).*

---

### Passo 3: Ligar e Configurar o Banco Cloud SQL (PostgreSQL)

- **Caso A — Você JÁ TEM uma instância Cloud SQL da etapa anterior (ex.: `dbpix` ou similar):**
  Defina abaixo o nome e a região que apareceram no `gcloud sql instances list` do Passo 1. Se ela estiver `STOPPED`, o comando já a religa automaticamente:

  ```bash
  export SQL_INSTANCE="dbpix"        # <-- troque pelo NAME da sua instância Cloud SQL
  export REGION="us-central1"        # <-- troque pela REGION da sua instância Cloud SQL

  # Liga a instância caso esteja pausada (leva ~2 a 3 min)
  gcloud sql instances patch "$SQL_INSTANCE" --activation-policy=ALWAYS
  ```

- **Caso B — Você NÃO TEM nenhuma instância Cloud SQL ainda (criar do zero):**
  ```bash
  export SQL_INSTANCE="dbpix"
  export REGION="us-central1"

  gcloud sql instances create "$SQL_INSTANCE" \
    --database-version=POSTGRES_16 \
    --edition=ENTERPRISE \
    --tier=db-f1-micro \
    --region="$REGION"
  ```

Agora crie o banco `banco_sd` e defina a senha do superusuário `postgres`:

> [!IMPORTANT]
> **Atenção à política de senha do Cloud SQL:** instâncias PostgreSQL recentes exigem **letra maiúscula + minúscula + número + caractere especial** (ex.: `'Sistemas#26'`). Use **aspas simples** ao redor da senha por causa do `#`!

```bash
gcloud sql databases create banco_sd --instance="$SQL_INSTANCE" || true

export DB_PASSWORD='Sistemas#26'
gcloud sql users set-password postgres --instance="$SQL_INSTANCE" --password="$DB_PASSWORD"
```
*(Os schemas isolados `account_svc` e `pix_svc`, as tabelas `contas` e `transacoes` e os usuários iniciais com hash `PBKDF2-SHA256` são criados automaticamente pelos microsserviços na primeira inicialização!)*

---

### Passo 4: Clonar o Repositório e Publicar as 4 Imagens no Artifact Registry

> [!NOTE]
> Contas estudantis no Cloud Shell bloqueiam `docker push` direto pela VM do terminal (`connection refused`). Por isso, nosso script `./scripts/build_and_push.sh` já utiliza o **Google Cloud Build (`cloudbuild.yaml`)**, que compila as **4 imagens *multi-stage* em paralelo** na rede interna do Google em ~1m45s!

```bash
rm -rf ~/Trabalho-SD
git clone https://github.com/ge4ever/Trabalho-SD.git ~/Trabalho-SD
cd ~/Trabalho-SD

export PROJECT_ID="$(gcloud config get-value project)"
export INSTANCE_CONNECTION_NAME="$(gcloud sql instances describe "$SQL_INSTANCE" --format='value(connectionName)')"
export DB_NAME="banco_sd"
export DB_USER="postgres"
export JWT_SECRET="$(openssl rand -hex 32)"

# Habilita APIs, cria o Artifact Registry 'banco-sd-repo' e publica as 4 imagens via Cloud Build
./scripts/build_and_push.sh
```

---

### Passo 5: Implantar os 4 Serviços no Google Cloud Run

**Primeiro é necessário configurar a senha do seu banco no script, ele irá pedir a sua senha, basta escrever no terminal**
```bash
read -rsp "Digite a senha do Cloud SQL: " DB_PASSWORD
echo
export DB_PASSWORD
```


```bash
./scripts/deploy_cloud_run.sh
```

**O que este script configura automaticamente para você:**
1. Concede a permissão `roles/cloudsql.client` para a conta de serviço padrão do seu Cloud Run.
2. Implanta `account-service` e `pix-service` com **`--use-http2`** (obrigatório para gRPC no Cloud Run), `--cpu-boost` (acelera o *Cold Start*), `--min-instances=0` (*scale-to-zero*) e túnel nativo do Cloud SQL.
3. Implanta o `api-gateway` injetando automaticamente as URLs HTTPS do `account-service` e do `pix-service` via variáveis de ambiente.
4. Implanta o `frontend` (Nginx Alpine) apontando para a URL HTTPS do seu `api-gateway`.
5. Imprime no final a **tabela Markdown pronta com os 4 links públicos HTTPS** da sua conta para colar no relatório!


**Para acompanhar os logs**
1. Abra o Cloud Loggin : https://console.cloud.google.com/logs/query
2. Na parte de consulta cole o filtro:
```bash
resource.type="cloud_run_revision"
```
3. Para ver especificamente as requisições no Gateway
```bash
resource.type="cloud_run_revision"
resource.labels.service_name="api-gateway"
```
---

### Dica para Economizar Créditos do GCP até a Apresentação
Os 4 serviços do **Cloud Run** têm `min-instances=0` (custo zero quando ninguém está acessando), mas o **Cloud SQL** cobra por hora enquanto fica ligado.
- **Para pausar o banco após testar:**
  ```bash
  gcloud sql instances patch "$SQL_INSTANCE" --activation-policy=NEVER
  ```
- **Para religar ~15 minutos antes da apresentação:**
  ```bash
  gcloud sql instances patch "$SQL_INSTANCE" --activation-policy=ALWAYS
  ```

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
