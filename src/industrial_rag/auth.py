"""Deterministic Bearer authentication and authorization for management APIs."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from fastapi import Request

from industrial_rag.errors import AppError, AppErrorCode

ActorRole = Literal["service", "admin"]

ADMIN_PASSWORD_MIN_LENGTH = 6
ADMIN_PASSWORD_MAX_LENGTH = 128
ADMIN_SESSION_TTL_SECONDS = 86400
ADMIN_SESSION_PREFIX = "adm_s1."
PBKDF2_ITERATIONS = 260_000


@dataclass(frozen=True, slots=True)
class AuthenticatedActor:
    role: ActorRole
    actor: str
    authenticated: bool = True
    credential_type: str = "bearer"


def local_development_actor() -> AuthenticatedActor:
    """Explicit local-only actor used when neither credential is configured."""
    return AuthenticatedActor(
        role="admin",
        actor="admin:local-dev",
        credential_type="local_dev",
    )


def _actor_id(role: ActorRole, token: str) -> str:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
    return f"{role}:{digest}"


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(f"{text}{padding}".encode("ascii"))


def hash_admin_password(password: str) -> str:
    """使用加盐 PBKDF2-HMAC-SHA256 生成管理员密码哈希。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_admin_password(password: str, stored_hash: str) -> bool:
    """以恒定时间校验明文密码是否匹配存储哈希。"""
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected_digest = bytes.fromhex(parts[3])
    except ValueError:
        return False
    if iterations < 10_000 or not salt or not expected_digest:
        return False
    actual_digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return secrets.compare_digest(actual_digest, expected_digest)


def derive_admin_session_secret(admin_api_key: str | None, fallback_secret: bytes) -> bytes:
    """派生管理员会话签名密钥；存在 ADMIN_API_KEY 时跨重启保持稳定。"""
    if admin_api_key:
        return hmac.new(
            b"ira-admin-session-v1",
            admin_api_key.encode("utf-8"),
            hashlib.sha256,
        ).digest()
    return fallback_secret


def issue_admin_session_token(
    *,
    secret: bytes,
    token_version: int,
    ttl_seconds: int = ADMIN_SESSION_TTL_SECONDS,
) -> tuple[str, int]:
    """签发带版本号与过期时间的管理员会话 Bearer Token。"""
    now = int(time.time())
    payload = {
        "role": "admin",
        "ver": int(token_version),
        "exp": now + int(ttl_seconds),
        "jti": secrets.token_hex(8),
    }
    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = _b64url_encode(sig)
    return f"{ADMIN_SESSION_PREFIX}{payload_b64}.{sig_b64}", int(ttl_seconds)


def verify_admin_session_token(
    token: str,
    *,
    secret: bytes,
    expected_token_version: int,
    revoked_jtis: set[str] | None = None,
) -> tuple[AuthenticatedActor, str] | None:
    """校验管理员密码会话 Token，返回 (AuthenticatedActor, jti)。"""
    if not token.startswith(ADMIN_SESSION_PREFIX):
        return None
    rest = token[len(ADMIN_SESSION_PREFIX) :]
    if "." not in rest:
        return None
    payload_b64, sig_b64 = rest.split(".", 1)
    if not payload_b64 or not sig_b64:
        return None
    try:
        actual_sig = _b64url_decode(sig_b64)
        expected_sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
        if not secrets.compare_digest(actual_sig, expected_sig):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("role") != "admin":
        return None
    if payload.get("ver") != expected_token_version:
        return None
    exp = payload.get("exp")
    jti = payload.get("jti")
    if not isinstance(exp, int) or exp <= int(time.time()):
        return None
    if not isinstance(jti, str) or not jti:
        return None
    if revoked_jtis and jti in revoked_jtis:
        return None
    actor = AuthenticatedActor(
        role="admin",
        actor=f"admin:pwd:{jti[:8]}",
        credential_type="password_session",
    )
    return actor, jti


def authenticate_bearer(
    authorization: str | None,
    *,
    service_api_key: str | None,
    admin_api_key: str | None,
    session_verifier: Callable[[str], AuthenticatedActor | None] | None = None,
) -> AuthenticatedActor | None:
    """Resolve a strict Bearer credential without exposing token material."""
    if authorization is None or not authorization.startswith("Bearer "):
        return None
    token = authorization.removeprefix("Bearer ")
    if not token or token.strip() != token:
        return None
    supplied = token.encode("utf-8")
    if admin_api_key is not None and secrets.compare_digest(
        supplied, admin_api_key.encode("utf-8")
    ):
        return AuthenticatedActor(role="admin", actor=_actor_id("admin", token))
    if service_api_key is not None and secrets.compare_digest(
        supplied, service_api_key.encode("utf-8")
    ):
        return AuthenticatedActor(role="service", actor=_actor_id("service", token))
    if session_verifier is not None:
        return session_verifier(token)
    return None


def require_authenticated_actor(request: Request) -> AuthenticatedActor:
    actor = getattr(request.state, "authenticated_actor", None)
    if not isinstance(actor, AuthenticatedActor):
        raise AppError(AppErrorCode.unauthorized, "未提供有效的服务凭据。", status_code=401)
    return actor


def require_admin_actor(request: Request) -> AuthenticatedActor:
    actor = require_authenticated_actor(request)
    if actor.role != "admin":
        raise AppError(
            AppErrorCode.admin_permission_required,
            "该操作需要管理员权限。",
            status_code=403,
        )
    return actor
