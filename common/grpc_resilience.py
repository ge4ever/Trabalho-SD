import os
import random
import threading
import time
from typing import Any, Callable, Optional
import grpc


RETRYABLE_STATUS_CODES = {
    grpc.StatusCode.UNAVAILABLE,
    grpc.StatusCode.DEADLINE_EXCEEDED,
    grpc.StatusCode.RESOURCE_EXHAUSTED,
    grpc.StatusCode.ABORTED,
}


class CircuitBreakerOpenError(RuntimeError):
    """Exceção disparada quando o Circuit Breaker está aberto (fail-fast)."""

    def __init__(self, service_name: str, retry_after_sec: float, last_error: str = ""):
        self.service_name = service_name
        self.retry_after_sec = round(max(retry_after_sec, 0.0), 2)
        self.last_error = last_error
        super().__init__(
            f"Circuito ABERTO para '{service_name}'. "
            f"Tente novamente em {self.retry_after_sec:.1f}s. Última falha: {last_error}"
        )


def parse_grpc_target(raw_host: str, default_port: int) -> tuple[str, bool]:
    """
    Normaliza o endereço de um microsserviço gRPC e detecta automaticamente TLS:
    - URLs Cloud Run (*.run.app ou https://...) utilizam porta 443 com TLS (grpc.secure_channel).
    - Endereços locais/Docker (localhost:50052, account-service:50052) utilizam canal inseguro local.
    """
    val = (raw_host or "").strip().rstrip("/")
    force_tls_env = os.getenv("GRPC_USE_TLS", "").strip().lower()

    explicit_https = val.startswith("https://")
    explicit_http = val.startswith("http://")

    if explicit_https:
        val = val[len("https://"):]
    elif explicit_http:
        val = val[len("http://"):]

    # Remove eventuais caminhos residuais de URL copiada do navegador
    if "/" in val:
        val = val.split("/", 1)[0]

    is_cloud_run_domain = ".run.app" in val

    if ":" not in val:
        port = 443 if (explicit_https or is_cloud_run_domain) else default_port
        target = f"{val}:{port}"
    else:
        target = val

    if force_tls_env in ("1", "true", "yes"):
        use_tls = True
    elif force_tls_env in ("0", "false", "no"):
        use_tls = False
    else:
        use_tls = explicit_https or is_cloud_run_domain or target.endswith(":443")

    return target, use_tls


def create_grpc_channel(raw_host: str, default_port: int = 50052) -> tuple[grpc.Channel, str, bool]:
    """Cria um canal gRPC configurado para Cloud Run (HTTP/2 + TLS) ou ambiente local."""
    target, use_tls = parse_grpc_target(raw_host, default_port)
    options = [
        ("grpc.keepalive_time_ms", 30_000),
        ("grpc.keepalive_timeout_ms", 10_000),
        ("grpc.http2.max_pings_without_data", 0),
        ("grpc.enable_retries", 1),
    ]
    if use_tls:
        credentials = grpc.ssl_channel_credentials()
        channel = grpc.secure_channel(target, credentials, options=options)
    else:
        channel = grpc.insecure_channel(target, options=options)
    return channel, target, use_tls


class CircuitBreaker:
    """
    Implementação thread-safe do padrão Circuit Breaker (CLOSED -> OPEN -> HALF_OPEN)
    para proteger chamadas síncronas gRPC contra quedas de microsserviços.
    """

    def __init__(
        self,
        service_name: str,
        failure_threshold: Optional[int] = None,
        recovery_timeout_sec: Optional[float] = None,
    ):
        self.service_name = service_name
        self.failure_threshold = failure_threshold or int(os.getenv("CB_FAILURE_THRESHOLD", "3"))
        self.recovery_timeout_sec = (
            recovery_timeout_sec
            if recovery_timeout_sec is not None
            else float(os.getenv("CB_RECOVERY_TIMEOUT_SEC", "15.0"))
        )
        self._lock = threading.Lock()
        self._state = "CLOSED"
        self._consecutive_failures = 0
        self._opened_at: float = 0.0
        self._last_error: str = ""
        self.total_calls = 0
        self.total_retries = 0
        self.total_failures = 0
        self.total_short_circuits = 0

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == "OPEN":
                elapsed = time.monotonic() - self._opened_at
                if elapsed >= self.recovery_timeout_sec:
                    self._state = "HALF_OPEN"
                    print(
                        f"[RESILIENCE][CIRCUIT-BREAKER] '{self.service_name}' mudou para HALF_OPEN "
                        f"após {elapsed:.1f}s de cooldown (testando recuperação).",
                        flush=True,
                    )
            return self._state

    def before_call(self) -> None:
        with self._lock:
            self.total_calls += 1
            if self._state == "OPEN":
                elapsed = time.monotonic() - self._opened_at
                if elapsed >= self.recovery_timeout_sec:
                    self._state = "HALF_OPEN"
                    print(
                        f"[RESILIENCE][CIRCUIT-BREAKER] '{self.service_name}' entrou em HALF_OPEN "
                        f"para chamada de sondagem.",
                        flush=True,
                    )
                else:
                    self.total_short_circuits += 1
                    remaining = self.recovery_timeout_sec - elapsed
                    raise CircuitBreakerOpenError(self.service_name, remaining, self._last_error)

    def record_retry(self) -> None:
        with self._lock:
            self.total_retries += 1

    def record_success(self) -> None:
        with self._lock:
            prev_state = self._state
            self._consecutive_failures = 0
            self._state = "CLOSED"
            self._last_error = ""
            if prev_state != "CLOSED":
                print(
                    f"[RESILIENCE][CIRCUIT-BREAKER] '{self.service_name}' RECUPERADO! "
                    f"Transição {prev_state} -> CLOSED.",
                    flush=True,
                )

    def record_failure(self, error_desc: str) -> None:
        with self._lock:
            self.total_failures += 1
            self._consecutive_failures += 1
            self._last_error = error_desc
            if self._state == "HALF_OPEN" or self._consecutive_failures >= self.failure_threshold:
                self._state = "OPEN"
                self._opened_at = time.monotonic()
                print(
                    f"[RESILIENCE][CIRCUIT-BREAKER] ALERTA: Circuito ABERTO para '{self.service_name}' "
                    f"após {self._consecutive_failures} falha(s) consecutiva(s). "
                    f"Fail-fast ativo por {self.recovery_timeout_sec:.1f}s. Motivo: {error_desc}",
                    flush=True,
                )

    def reset(self) -> None:
        with self._lock:
            self._state = "CLOSED"
            self._consecutive_failures = 0
            self._opened_at = 0.0
            self._last_error = ""

    def snapshot(self) -> dict[str, Any]:
        current_state = self.state
        with self._lock:
            remaining = 0.0
            if self._state == "OPEN":
                remaining = max(0.0, self.recovery_timeout_sec - (time.monotonic() - self._opened_at))
            return {
                "service": self.service_name,
                "state": current_state,
                "consecutive_failures": self._consecutive_failures,
                "failure_threshold": self.failure_threshold,
                "recovery_timeout_sec": self.recovery_timeout_sec,
                "retry_after_sec": round(remaining, 2),
                "total_calls": self.total_calls,
                "total_retries": self.total_retries,
                "total_failures": self.total_failures,
                "total_short_circuits": self.total_short_circuits,
                "last_error": self._last_error,
            }


def call_grpc_with_retry(
    operation_name: str,
    raw_host: str,
    default_port: int,
    rpc_callable: Callable[[grpc.Channel, float], Any],
    circuit_breaker: Optional[CircuitBreaker] = None,
    max_attempts: Optional[int] = None,
    initial_backoff_ms: Optional[int] = None,
    timeout_sec: Optional[float] = None,
) -> tuple[Any, dict[str, Any]]:
    """
    Executa uma chamada gRPC protegida por:
    1. Circuit Breaker (fail-fast quando o microsserviço alvo está indisponível).
    2. Retries automáticos com Exponential Backoff + Jitter para absorver Cold Starts
       no Cloud Run e falhas transitórias de rede/instância.
    3. Logs detalhados no stdout para auditoria em tempo real no Google Cloud Logging.
    """
    if circuit_breaker is not None:
        circuit_breaker.before_call()

    attempts_limit = max(1, max_attempts or int(os.getenv("GRPC_MAX_ATTEMPTS", "3")))
    base_backoff_sec = (initial_backoff_ms or int(os.getenv("GRPC_INITIAL_BACKOFF_MS", "350"))) / 1000.0
    per_call_timeout = timeout_sec or float(os.getenv("GRPC_TIMEOUT_SEC", "8.0"))

    start_total = time.monotonic()
    last_exc: Optional[grpc.RpcError] = None

    for attempt in range(1, attempts_limit + 1):
        attempt_start = time.monotonic()
        channel, target, use_tls = create_grpc_channel(raw_host, default_port)
        try:
            with channel:
                response = rpc_callable(channel, per_call_timeout)

            elapsed_ms = round((time.monotonic() - start_total) * 1000, 1)
            if circuit_breaker is not None:
                circuit_breaker.record_success()

            if attempt > 1:
                print(
                    f"[RESILIENCE][RECOVERED] '{operation_name}' em {target} (TLS={use_tls}) "
                    f"SUCESSO na tentativa {attempt}/{attempts_limit} (tempo total={elapsed_ms}ms).",
                    flush=True,
                )

            meta = {
                "target": target,
                "tls": use_tls,
                "attempts": attempt,
                "max_attempts": attempts_limit,
                "elapsed_ms": elapsed_ms,
            }
            return response, meta

        except grpc.RpcError as exc:
            last_exc = exc
            code = exc.code() if hasattr(exc, "code") else grpc.StatusCode.UNKNOWN
            details = exc.details() if hasattr(exc, "details") else str(exc)
            attempt_ms = round((time.monotonic() - attempt_start) * 1000, 1)

            is_retryable = code in RETRYABLE_STATUS_CODES
            if not is_retryable:
                # Erros não transitórios (ex: INVALID_ARGUMENT) não abrem circuito nem fazem retry
                raise

            if attempt < attempts_limit:
                if circuit_breaker is not None:
                    circuit_breaker.record_retry()
                backoff = min(3.0, base_backoff_sec * (2 ** (attempt - 1)))
                jitter = random.uniform(0.0, backoff * 0.25)
                sleep_sec = backoff + jitter
                print(
                    f"[RESILIENCE][RETRY] Falha transitória em '{operation_name}' -> {target} "
                    f"(tentativa {attempt}/{attempts_limit}, código={code.name}, {attempt_ms}ms): {details}. "
                    f"Aguardando {sleep_sec:.2f}s (exponential backoff) antes da próxima tentativa...",
                    flush=True,
                )
                time.sleep(sleep_sec)
            else:
                total_ms = round((time.monotonic() - start_total) * 1000, 1)
                err_summary = f"{code.name}: {details}"
                print(
                    f"[RESILIENCE][EXHAUSTED] Todas as {attempts_limit} tentativas falharam para "
                    f"'{operation_name}' -> {target} após {total_ms}ms. Último erro: {err_summary}",
                    flush=True,
                )
                if circuit_breaker is not None:
                    circuit_breaker.record_failure(err_summary)
                raise

    assert last_exc is not None
    raise last_exc
