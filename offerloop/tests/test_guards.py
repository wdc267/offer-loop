"""Guardrail tests with no live credentials or network access."""

from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.interviews.engine import generate, run_job
from offerloop.runtime.models import LiveModel
from offerloop.infrastructure.storage import connect


@pytest.mark.parametrize(
    "stage,invalid",
    [
        ("plan", {}),
        ("plan", {"questions": ["a"] * 8}),
        ("follow", {"question": 123}),
        (
            "score",
            {"quote": "虚构", "feedback": "评价", "variant": "问题", "verdict": "达标"},
        ),
        ("score", {"quote": ""}),
        ("score", []),
    ],
)
def test_invalid_output(stage, invalid):
    """Only one repair is permitted and bad citations never pass."""
    model = Mock()
    model.call.return_value = invalid
    assert generate(model, stage, {"answer": "原话"}) is None
    assert model.call.call_count == 2


def test_late_result(tmp_path):
    """Expired operations fall back without a second remote call."""
    db = tmp_path / "late.db"
    client = TestClient(create_app(db))
    assert client.get("/api/mode").json()["mode"] == "demo"
    assert client.get("/api/sessions/" + str(uuid4())).status_code == 404
    s = client.post(
        "/api/sessions", json={"fact": "检索", "jd": "检索", "confirmed": True}
    ).json()
    url = "/api/sessions/" + s["id"]
    assert client.post(url + "/practice", json={"revision": 0}).status_code == 409
    with connect(db, True) as con:
        con.execute("UPDATE jobs SET token='old',lease=45")
    model = Mock(mode="demo")
    assert not run_job(db, model, lambda: 44)
    assert run_job(db, model, lambda: 46)
    model.call.assert_not_called()
    current = client.get(url).json()
    assert current["notice"] and "plan" not in current
    assert (
        client.post(
            url + "/answers",
            json={"revision": 0, "answer": "原话", "key": str(uuid4())},
        ).status_code
        == 409
    )


def test_analysis_call_limits_scale_with_input(tmp_path, monkeypatch):
    """分析阶段输出上限和预留随输入变长提高，其他阶段保持固定值。"""
    monkeypatch.setattr("offerloop.runtime.models.model_key", lambda: "fixture")
    payloads = []

    def fake_post(*args, **kwargs):
        """记录请求 JSON 并返回可解析的模型响应。"""
        payloads.append(kwargs["json"])
        return httpx.Response(
            200,
            request=httpx.Request("POST", args[0]),
            json={
                "usage": {"prompt_tokens": 8, "completion_tokens": 9},
                "choices": [{"message": {"content": '{"question":"理由？"}'}}],
            },
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    model = LiveModel(tmp_path / "dynamic-budget.db")
    model.call("follow", {"answer": "短"})
    model.call("analysis", {"fact": "短经历", "jd": "要求 Python", "role": "后端开发"})
    model.call(
        "analysis",
        {"fact": "负责接口开发。" * 650, "jd": "要求 Python", "role": "后端开发"},
    )
    with connect(tmp_path / "dynamic-budget.db", True) as con:
        reserves = [
            row[0] for row in con.execute("SELECT reserve FROM calls ORDER BY id")
        ]
    assert payloads[0]["max_tokens"] == 900
    assert reserves[0] == pytest.approx(0.05)
    assert payloads[1]["max_tokens"] == 1600
    assert reserves[1] == pytest.approx(0.05)
    assert payloads[2]["max_tokens"] > payloads[1]["max_tokens"]
    assert reserves[2] > reserves[1]


def test_ledger(tmp_path, monkeypatch):
    """Check reservations, token accounting and hard budget with fake HTTP."""
    monkeypatch.setattr(
        "offerloop.api.platform.dotenv_values",
        lambda _: {
            "MINI_AGENT_BASE_URL": "https://api.deepseek.com",
            "MINI_AGENT_MODEL": "deepseek-flash",
            "MINI_AGENT_API_KEY": "fixture",
        },
    )
    fake = Mock(
        return_value=httpx.Response(
            200,
            request=httpx.Request("POST", "https://example.org"),
            json={
                "usage": {"prompt_tokens": 8, "completion_tokens": 9},
                "choices": [{"message": {"content": '{"question":"理由？"}'}}],
            },
        )
    )
    monkeypatch.setattr(httpx, "post", fake)
    db = tmp_path / "budget.db"
    model = LiveModel(db)
    assert model.call("follow", {})["question"] == "理由？"
    with connect(db, True) as con:
        assert con.execute("SELECT output FROM calls").fetchone()[0] == 9
        con.execute("UPDATE calls SET reserve=5")
    with pytest.raises(RuntimeError):
        model.call("follow", {})
    with pytest.raises(ValueError):
        model.call("follow", {"answer": "A" * 16001})
    assert fake.call_count == 1
