"""管理员密码设置、登录、修改密码与会话注销路由。"""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from industrial_rag.auth import (
    ADMIN_PASSWORD_MAX_LENGTH,
    ADMIN_PASSWORD_MIN_LENGTH,
    ADMIN_SESSION_PREFIX,
    AuthenticatedActor,
    derive_admin_session_secret,
    hash_admin_password,
    issue_admin_session_token,
    require_admin_actor,
    verify_admin_password,
    verify_admin_session_token,
)
from industrial_rag.db.models import AdminCredential
from industrial_rag.db.session import get_session
from industrial_rag.errors import AppError, AppErrorCode

router = APIRouter(prefix="/v1/admin/auth", tags=["admin-auth"])

_CREDENTIAL_ID = "default"


class AdminAuthStatusResponse(BaseModel):
    password_configured: bool
    min_password_length: int = ADMIN_PASSWORD_MIN_LENGTH


class AdminPasswordSetupRequest(BaseModel):
    password: str
    confirm_password: str | None = None


class AdminPasswordLoginRequest(BaseModel):
    password: str


class AdminPasswordChangeRequest(BaseModel):
    current_password: str | None = None
    new_password: str
    confirm_password: str | None = None


class AdminAuthTokenResponse(BaseModel):
    token: str
    expires_in: int
    password_configured: bool = True


def _validate_password_policy(password: str, confirm_password: str | None) -> None:
    if (
        not password
        or not password.strip()
        or len(password) < ADMIN_PASSWORD_MIN_LENGTH
        or len(password) > ADMIN_PASSWORD_MAX_LENGTH
    ):
        raise AppError(
            AppErrorCode.admin_password_policy,
            f"密码长度需为 {ADMIN_PASSWORD_MIN_LENGTH}～{ADMIN_PASSWORD_MAX_LENGTH} 位非空字符。",
            status_code=422,
        )
    if confirm_password is not None and password != confirm_password:
        raise AppError(
            AppErrorCode.admin_password_policy,
            "两次输入的密码不一致。",
            status_code=422,
        )


def _ensure_session_secret(request: Request) -> bytes:
    secret: bytes | None = getattr(request.app.state, "admin_session_secret", None)
    if secret is None:
        admin_api_key: str | None = getattr(request.app.state, "admin_api_key", None)
        secret = derive_admin_session_secret(admin_api_key, secrets.token_bytes(32))
        request.app.state.admin_session_secret = secret
    return secret


@router.get("/status", response_model=AdminAuthStatusResponse)
async def get_admin_auth_status(
    session: AsyncSession = Depends(get_session),
) -> AdminAuthStatusResponse:
    """查询管理员登录密码是否已配置（公开接口，不泄露任何凭据）。"""
    cred = await session.get(AdminCredential, _CREDENTIAL_ID)
    return AdminAuthStatusResponse(
        password_configured=cred is not None,
        min_password_length=ADMIN_PASSWORD_MIN_LENGTH,
    )


@router.post("/setup", response_model=AdminAuthTokenResponse)
async def setup_admin_password(
    payload: AdminPasswordSetupRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> AdminAuthTokenResponse:
    """首次设置管理员密码，设置完成后立即签发管理员会话 Token。"""
    _validate_password_policy(payload.password, payload.confirm_password)

    existing = await session.get(AdminCredential, _CREDENTIAL_ID)
    if existing is not None:
        raise AppError(
            AppErrorCode.admin_password_already_set,
            "管理员密码已设置，请直接登录。",
            status_code=409,
        )

    cred = AdminCredential(
        id=_CREDENTIAL_ID,
        password_hash=hash_admin_password(payload.password),
        token_version=1,
    )
    session.add(cred)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(
            AppErrorCode.admin_password_already_set,
            "管理员密码已设置，请直接登录。",
            status_code=409,
        ) from exc

    request.app.state.admin_password_token_version = cred.token_version
    request.app.state.revoked_admin_jtis = set()

    secret = _ensure_session_secret(request)
    token, expires_in = issue_admin_session_token(
        secret=secret,
        token_version=cred.token_version,
    )
    return AdminAuthTokenResponse(
        token=token,
        expires_in=expires_in,
        password_configured=True,
    )


@router.post("/login", response_model=AdminAuthTokenResponse)
async def login_admin_password(
    payload: AdminPasswordLoginRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> AdminAuthTokenResponse:
    """使用已设置的管理员密码登录并签发会话 Token。"""
    cred = await session.get(AdminCredential, _CREDENTIAL_ID)
    if cred is None:
        raise AppError(
            AppErrorCode.admin_password_not_configured,
            "尚未设置管理员密码，请先完成首次密码设置。",
            status_code=409,
        )
    if not payload.password or not verify_admin_password(payload.password, cred.password_hash):
        raise AppError(
            AppErrorCode.admin_password_invalid,
            "管理员密码错误，请重新输入。",
            status_code=401,
        )

    request.app.state.admin_password_token_version = cred.token_version
    secret = _ensure_session_secret(request)
    token, expires_in = issue_admin_session_token(
        secret=secret,
        token_version=cred.token_version,
    )
    return AdminAuthTokenResponse(
        token=token,
        expires_in=expires_in,
        password_configured=True,
    )


@router.post("/change-password", response_model=AdminAuthTokenResponse)
async def change_admin_password(
    payload: AdminPasswordChangeRequest,
    request: Request,
    actor: AuthenticatedActor = Depends(require_admin_actor),
    session: AsyncSession = Depends(get_session),
) -> AdminAuthTokenResponse:
    """修改或通过主管理员凭据重置管理员登录密码，并吊销旧会话 Token。"""
    _validate_password_policy(payload.new_password, payload.confirm_password)

    cred = await session.get(AdminCredential, _CREDENTIAL_ID)
    if cred is not None:
        if actor.credential_type == "password_session":
            if not payload.current_password or not verify_admin_password(
                payload.current_password, cred.password_hash
            ):
                raise AppError(
                    AppErrorCode.admin_password_invalid,
                    "当前管理员密码错误，请重新输入。",
                    status_code=401,
                )
        cred.password_hash = hash_admin_password(payload.new_password)
        cred.token_version += 1
        token_version = cred.token_version
    else:
        token_version = 1
        cred = AdminCredential(
            id=_CREDENTIAL_ID,
            password_hash=hash_admin_password(payload.new_password),
            token_version=token_version,
        )
        session.add(cred)

    await session.flush()
    request.app.state.admin_password_token_version = token_version
    request.app.state.revoked_admin_jtis = set()

    secret = _ensure_session_secret(request)
    token, expires_in = issue_admin_session_token(
        secret=secret,
        token_version=token_version,
    )
    return AdminAuthTokenResponse(
        token=token,
        expires_in=expires_in,
        password_configured=True,
    )


@router.post("/logout")
async def logout_admin_session(
    request: Request,
    _actor: AuthenticatedActor = Depends(require_admin_actor),
) -> dict[str, str]:
    """吊销当前管理员密码会话 Token。"""
    authorization = request.headers.get("Authorization")
    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        if token.startswith(ADMIN_SESSION_PREFIX):
            secret = _ensure_session_secret(request)
            expected_version = int(
                getattr(request.app.state, "admin_password_token_version", 1)
            )
            verified = verify_admin_session_token(
                token,
                secret=secret,
                expected_token_version=expected_version,
            )
            if verified is not None:
                revoked: set[str] | None = getattr(
                    request.app.state, "revoked_admin_jtis", None
                )
                if revoked is None:
                    revoked = set()
                    request.app.state.revoked_admin_jtis = revoked
                revoked.add(verified[1])
    return {"status": "ok"}
