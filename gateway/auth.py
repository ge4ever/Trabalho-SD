import datetime
from functools import wraps
from flask import g, jsonify, request
import jwt

from gateway.config import JWT_ALGORITHM, JWT_EXPIRATION_HOURS, get_jwt_secret


def issue_jwt_token(chave_pix: str, titular: str, is_admin: bool = False) -> str:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    exp_time = now_utc + datetime.timedelta(hours=JWT_EXPIRATION_HOURS)
    payload = {
        "sub": chave_pix,
        "titular": titular,
        "is_admin": bool(is_admin),
        "iat": now_utc,
        "exp": exp_time,
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


def can_access_account(target_chave_pix: str) -> bool:
    """
    Garante isolamento de autorização: um usuário autenticado só pode consultar
    saldo/histórico ou debitar de sua própria conta (claim 'sub' do JWT),
    exceto caso possua permissão administrativa explícita ('is_admin').
    """
    usuario = getattr(g, "usuario", None) or {}
    if usuario.get("is_admin") is True:
        return True
    return usuario.get("sub", "").strip() == (target_chave_pix or "").strip()


def jwt_required(fn):
    @wraps(fn)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get("Authorization")
        if not auth_header:
            return jsonify({
                "sucesso": False,
                "mensagem": (
                    "Cabeçalho de autenticação ausente. "
                    "Forneça o token no formato 'Authorization: Bearer <token>'."
                ),
            }), 401

        partes = auth_header.strip().split(" ")
        if len(partes) != 2 or partes[0].lower() != "bearer":
            return jsonify({
                "sucesso": False,
                "mensagem": "Formato de token inválido. Esperado 'Bearer <token>'.",
            }), 401

        token = partes[1]
        try:
            payload = jwt.decode(token, get_jwt_secret(), algorithms=[JWT_ALGORITHM])
            g.usuario = payload
        except jwt.ExpiredSignatureError:
            return jsonify({
                "sucesso": False,
                "mensagem": "Sessão expirada. O token JWT informado expirou.",
            }), 401
        except jwt.InvalidTokenError as exc:
            return jsonify({
                "sucesso": False,
                "mensagem": f"Token JWT inválido: {exc}.",
            }), 401

        return fn(*args, **kwargs)

    return decorated_function
