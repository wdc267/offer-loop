"""Built-in role rows must persist editable names and JDs."""

from fastapi.testclient import TestClient
from offerloop.app import create_app


def test_builtin_role_profiles_ship_detailed_default_jds(tmp_path):
    """内置岗位默认 JD 包含岗位职责、任职要求与加分项，并保留原考察重点。"""
    client = TestClient(create_app(tmp_path / "roles.db"))
    profiles = client.get("/api/role-profiles").json()
    assert len(profiles) == 7
    for profile in profiles:
        assert profile["id"] is None
        assert profile["revision"] == 0
        assert profile["focus"]
        assert profile["jd"] != profile["focus"]
        assert len(profile["jd"]) <= 2000
        for section in ("【岗位职责】", "【任职要求】", "【加分项】"):
            assert section in profile["jd"]


def test_backend_default_jd_covers_expanded_sections(tmp_path):
    """后端内置默认 JD 覆盖职责、要求、加分项、技术栈与业务方向且不超长度上限。"""
    client = TestClient(create_app(tmp_path / "backend-role.db"))
    backend = next(
        p for p in client.get("/api/role-profiles").json() if p["key"] == "后端开发"
    )
    assert len(backend["jd"]) <= 2000
    for section in (
        "【岗位职责】",
        "【任职要求】",
        "【加分项】",
        "【常见技术栈】",
        "【常见业务方向】",
    ):
        assert section in backend["jd"]
    for keyword in (
        "高并发",
        "分布式",
        "Redis",
        "Kafka",
        "MySQL",
        "Spring Boot",
        "Go",
        "Docker/Kubernetes",
        "AI Coding",
    ):
        assert keyword in backend["jd"]
    assert backend["focus"] == "接口设计、数据库事务、并发与缓存"


def test_template_edits_persist_and_guard_revision(tmp_path):
    """Editing one template updates its saved target, leaving other templates intact."""
    client = TestClient(create_app(tmp_path / "roles.db"))
    profiles = client.get("/api/role-profiles").json()
    original = next(p for p in profiles if p["key"] == "AI 应用开发")
    saved = client.put(
        "/api/role-profiles/AI 应用开发",
        json={"name": "AI 开发工程师", "jd": "开发 Python 服务", "revision": 0},
    ).json()
    assert saved["name"] == "AI 开发工程师"
    assert saved["revision"] == 1
    assert client.get("/api/targets/" + saved["id"]).json()["jd"] == "开发 Python 服务"
    assert (
        next(
            p
            for p in client.get("/api/role-profiles").json()
            if p["key"] == original["key"]
        )["name"]
        == saved["name"]
    )
    assert (
        client.put(
            "/api/role-profiles/AI 应用开发",
            json={"name": "旧稿", "jd": "", "revision": 0},
        ).status_code
        == 409
    )
    assert (
        client.put(
            "/api/role-profiles/不存在", json={"name": "名称", "jd": "", "revision": 0}
        ).status_code
        == 404
    )
