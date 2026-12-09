"""Behavioral tests for admin password setup, login, change-password, and logout."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from industrial_rag.api import create_app
from industrial_rag.config import Settings
from industrial_rag.db.session import reset_for_testing

SERVICE_KEY = "pwd-test-service-credential-012345"
ADMIN_KEY = "pwd-test-admin-credential-01234567"


class _DummyRuntime:
    def close(self) -> None:
        return None


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'admin_pwd.db').as_posix()}"
    )
    reset_for_testing()
    settings = Settings.from_mapping(
        {
            "DASHSCOPE_API_KEY": "offline-provider-key",
            "SERVICE_API_KEY": SERVICE_KEY,
            "ADMIN_API_KEY": ADMIN_KEY,
            "IRA_FEEDBACK_RATE_LIMIT_PER_MINUTE": "100",
        }
    )
    app = create_app(settings=settings, runtime_factory=lambda _s: _DummyRuntime())
    with TestClient(app) as test_client:
        yield test_client
    reset_for_testing()


def test_admin_password_full_lifecycle(client: TestClient) -> None:
    # 1. 初始状态未配置密码，登录返回 409 ADMIN_PASSWORD_NOT_CONFIGURED
    status_res = client.get("/v1/admin/auth/status")
    assert status_res.status_code == 200
    assert status_res.json() == {"password_configured": False, "min_password_length": 6}

    login_before_setup = client.post("/v1/admin/auth/login", json={"password": "secret123"})
    assert login_before_setup.status_code == 409
    assert login_before_setup.json()["code"] == "ADMIN_PASSWORD_NOT_CONFIGURED"

    # 2. 弱密码或两次密码不一致被拒绝
    short_setup = client.post(
        "/v1/admin/auth/setup",
        json={"password": "123", "confirm_password": "123"},
    )
    assert short_setup.status_code == 422
    assert short_setup.json()["code"] == "ADMIN_PASSWORD_POLICY"

    mismatch_setup = client.post(
        "/v1/admin/auth/setup",
        json={"password": "secret123", "confirm_password": "secret456"},
    )
    assert mismatch_setup.status_code == 422
    assert mismatch_setup.json()["code"] == "ADMIN_PASSWORD_POLICY"

    # 3. 首次设置成功并返回会话 Token
    setup_res = client.post(
        "/v1/admin/auth/setup",
        json={"password": "Admin@2026", "confirm_password": "Admin@2026"},
    )
    assert setup_res.status_code == 200
    setup_payload = setup_res.json()
    assert setup_payload["password_configured"] is True
    assert setup_payload["token"].startswith("adm_s1.")
    assert setup_payload["expires_in"] == 86400
    first_token = setup_payload["token"]

    # 状态变为已配置，重复 setup 返回 409
    assert client.get("/v1/admin/auth/status").json()["password_configured"] is True
    dup_setup = client.post(
        "/v1/admin/auth/setup",
        json={"password": "Other@2026", "confirm_password": "Other@2026"},
    )
    assert dup_setup.status_code == 409
    assert dup_setup.json()["code"] == "ADMIN_PASSWORD_ALREADY_SET"

    # 4. 会话 Token 可访问受保护的管理端接口
    metrics_res = client.get(
        "/v1/admin/feedback/metrics",
        headers={"Authorization": f"Bearer {first_token}"},
    )
    assert metrics_res.status_code == 200

    # 5. 错误密码返回 401，正确密码可登录获取新会话 Token
    bad_login = client.post("/v1/admin/auth/login", json={"password": "wrong-password"})
    assert bad_login.status_code == 401
    assert bad_login.json()["code"] == "ADMIN_PASSWORD_INVALID"

    ok_login = client.post("/v1/admin/auth/login", json={"password": "Admin@2026"})
    assert ok_login.status_code == 200
    login_token = ok_login.json()["token"]
    assert login_token.startswith("adm_s1.")

    # 6. 修改密码校验当前密码，修改后旧会话立即失效，新密码生效
    bad_change = client.post(
        "/v1/admin/auth/change-password",
        json={
            "current_password": "wrong-password",
            "new_password": "NewAdmin@2026",
            "confirm_password": "NewAdmin@2026",
        },
        headers={"Authorization": f"Bearer {login_token}"},
    )
    assert bad_change.status_code == 401
    assert bad_change.json()["code"] == "ADMIN_PASSWORD_INVALID"

    ok_change = client.post(
        "/v1/admin/auth/change-password",
        json={
            "current_password": "Admin@2026",
            "new_password": "NewAdmin@2026",
            "confirm_password": "NewAdmin@2026",
        },
        headers={"Authorization": f"Bearer {login_token}"},
    )
    assert ok_change.status_code == 200
    changed_token = ok_change.json()["token"]

    assert (
        client.get(
            "/v1/admin/feedback/metrics",
            headers={"Authorization": f"Bearer {first_token}"},
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/v1/admin/feedback/metrics",
            headers={"Authorization": f"Bearer {login_token}"},
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/v1/admin/feedback/metrics",
            headers={"Authorization": f"Bearer {changed_token}"},
        ).status_code
        == 200
    )

    assert client.post("/v1/admin/auth/login", json={"password": "Admin@2026"}).status_code == 401
    assert client.post("/v1/admin/auth/login", json={"password": "NewAdmin@2026"}).status_code == 200

    # 7. 原 ADMIN_API_KEY Bearer 凭据依然有效，并可直接重置管理员密码
    assert (
        client.get(
            "/v1/admin/feedback/metrics",
            headers={"Authorization": f"Bearer {ADMIN_KEY}"},
        ).status_code
        == 200
    )
    reset_res = client.post(
        "/v1/admin/auth/change-password",
        json={
            "new_password": "Recovered@2026",
            "confirm_password": "Recovered@2026",
        },
        headers={"Authorization": f"Bearer {ADMIN_KEY}"},
    )
    assert reset_res.status_code == 200
    recovered_token = reset_res.json()["token"]

    # 8. logout 会立即吊销当前会话 Token
    logout_res = client.post(
        "/v1/admin/auth/logout",
        headers={"Authorization": f"Bearer {recovered_token}"},
    )
    assert logout_res.status_code == 200
    assert (
        client.get(
            "/v1/admin/feedback/metrics",
            headers={"Authorization": f"Bearer {recovered_token}"},
        ).status_code
        == 401
    )
