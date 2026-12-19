"""Role deletion must not resurrect defaults or modify interview history."""

from fastapi.testclient import TestClient
from offerloop.app import create_app


def test_delete_builtin_and_custom_roles(tmp_path):
    """Hide a built-in default and remove a custom target permanently."""
    client = TestClient(create_app(tmp_path / "roles.db"))
    assert client.delete("/api/role-profiles/AI 应用开发").status_code == 200
    assert not any(
        p["key"] == "AI 应用开发" for p in client.get("/api/role-profiles").json()
    )
    target = client.post(
        "/api/targets", json={"name": "自建岗位", "jd": "Python"}
    ).json()
    assert client.delete("/api/targets/" + target["id"]).status_code == 200
    assert client.get("/api/targets/" + target["id"]).status_code == 404
    assert client.delete("/api/role-profiles/不存在").status_code == 404
    saved = client.put(
        "/api/role-profiles/后端开发",
        json={"name": "服务开发", "jd": "Go", "revision": 0},
    ).json()
    assert client.delete("/api/targets/" + saved["id"]).status_code == 200
    assert not any(
        p["key"] == "后端开发" for p in client.get("/api/role-profiles").json()
    )
    assert "后端开发" not in client.get("/api/roles").json()
