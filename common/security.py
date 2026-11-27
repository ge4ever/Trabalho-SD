import hashlib
import hmac
import secrets

PBKDF2_PREFIX = "pbkdf2:sha256"
DEFAULT_ITERATIONS = 260_000


def hash_password(password: str, iterations: int = DEFAULT_ITERATIONS) -> str:
    """Gera hash seguro PBKDF2-HMAC-SHA256 com salt criptográfico aleatório."""
    if not isinstance(password, str) or not password:
        raise ValueError("A senha não pode ser vazia.")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        iterations,
    )
    return f"{PBKDF2_PREFIX}:{iterations}${salt}${dk.hex()}"


def is_password_hashed(stored_value: str) -> bool:
    return isinstance(stored_value, str) and stored_value.startswith(f"{PBKDF2_PREFIX}:")


def verify_password(stored_value: str, candidate: str) -> tuple[bool, bool]:
    """
    Valida a senha informada contra o valor persistido no banco.

    Retorna (autenticado: bool, requer_migracao_hash: bool).
    Caso o banco possua registros antigos em texto puro de etapas anteriores,
    autentica com comparação em tempo constante e sinaliza atualização automática para hash.
    """
    if not stored_value or not candidate:
        return False, False

    if is_password_hashed(stored_value):
        try:
            header, salt, expected_hex = stored_value.split("$", 2)
            iterations = int(header.split(":")[2])
            dk = hashlib.pbkdf2_hmac(
                "sha256",
                candidate.encode("utf-8"),
                salt.encode("utf-8"),
                iterations,
            )
            return hmac.compare_digest(dk.hex(), expected_hex), False
        except (ValueError, IndexError):
            return False, False

    matched = hmac.compare_digest(str(stored_value), str(candidate))
    return matched, matched
