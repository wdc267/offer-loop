"""Authentication rejection paths and Skill routing invariants."""

from fastapi.testclient import TestClient
from offerloop.api.accounts import account_app
from offerloop.domains.roles.skills import select_skill
import json
import pytest
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


def test_auth_limits_separate_clients_behind_trusted_proxy(tmp_path):
    app = ProxyHeadersMiddleware(
        account_app(tmp_path / "users"), trusted_hosts="172.30.88.2"
    )
    client = TestClient(app, client=("172.30.88.2", 50000))
    for _ in range(20):
        assert (
            client.post(
                "/api/auth/login",
                content=b"not-json",
                headers={"X-Forwarded-For": "192.0.2.1"},
            ).status_code
            == 422
        )
    assert (
        client.post(
            "/api/auth/login",
            content=b"not-json",
            headers={"X-Forwarded-For": "192.0.2.1"},
        ).status_code
        == 429
    )
    assert (
        client.post(
            "/api/auth/login",
            content=b"not-json",
            headers={"X-Forwarded-For": "192.0.2.2"},
        ).status_code
        == 422
    )


def test_untrusted_client_cannot_rotate_forwarded_address(tmp_path):
    app = ProxyHeadersMiddleware(
        account_app(tmp_path / "users"), trusted_hosts="172.30.88.2"
    )
    client = TestClient(app, client=("192.0.2.3", 50000))
    for index in range(21):
        response = client.post(
            "/api/auth/login",
            content=b"not-json",
            headers={"X-Forwarded-For": f"198.51.100.{index + 1}"},
        )
        assert response.status_code == (422 if index < 20 else 429)


def test_account_registration_limits_and_input(tmp_path):
    app = account_app(tmp_path / "users")
    client = TestClient(app)
    assert (
        client.post(
            "/api/auth/register", json={"username": "a", "password": "short"}
        ).status_code
        == 422
    )
    assert client.post("/api/auth/register", content=b"not-json").status_code == 422
    assert (
        client.post(
            "/api/auth/register",
            json={"username": "valid", "password": "synthetic-password"},
            headers={"Origin": "https://foreign.example"},
        ).status_code
        == 403
    )
    assert client.post(
        "/api/auth/register",
        json={"username": "valid", "password": "synthetic-password"},
    ).is_success
    assert (
        client.post(
            "/api/auth/register",
            json={"username": "valid", "password": "synthetic-password"},
        ).status_code
        == 409
    )
    assert client.get("/api/auth/me").json()["authenticated"]
    for _ in range(20):
        response = client.post(
            "/api/auth/login",
            json={"username": "missing", "password": "synthetic-password"},
        )
    assert response.status_code == 429


def test_skill_function_and_recruitment_scenario_are_composed():
    banking = select_skill("银行测试开发", "自动化用例")
    assert banking["id"] == "testing"
    assert banking["scenario"]["id"] == "banking"
    assert any(t["key"] == "protection" for t in banking["topics"])
    assert select_skill("自定义职位", "Vue 组件浏览器")["id"] == "frontend"
    assert select_skill("银行科技", "事务")["id"] == "banking"


def test_duplicate_skill_registry_is_not_silently_enabled(monkeypatch):
    from offerloop.domains.roles.skills import registry

    values = registry()
    monkeypatch.setattr(
        "offerloop.domains.roles.skills.Path.read_text",
        lambda *a, **kw: json.dumps([values[0], values[0]]),
    )
    with pytest.raises(ValueError, match="duplicate_skill_id"):
        registry()
