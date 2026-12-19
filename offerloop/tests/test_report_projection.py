"""Report source/version and incomplete-score projections from frozen state."""

from offerloop.infrastructure.storage import public


def test_report_reference_mismatch_never_becomes_valid_citation():
    state = {
        "id": "s",
        "phase": "report",
        "revision": 1,
        "history": [{"main_index": 0}, {"main_index": 1}, {"main_index": 2}],
        "notice": "",
        "mode": "live",
        "question": "",
        "refs": [
            {
                "id": "r",
                "version": "v1",
                "source": "notes",
                "content": "original evidence",
            }
        ],
        "question_sources": {
            "0": {"id": "r", "version": "v1", "start": 0, "length": 8},
            "1": {"id": "r", "version": "v0", "start": 0, "length": 8},
        },
        "report": [
            {"status": "live", "score": 90},
            {"status": "pending"},
            {"status": "skipped"},
        ],
    }
    result = public(state)
    assert result["sources"] == ["notes · original", "来源已失效", "历史记录未绑定来源"]
    assert result["summary"] == {
        "score": 90,
        "assessed_main": 1,
        "answered_main": 3,
        "pending": 1,
        "complete": False,
    }
    state["refs"] = []
    assert public(state)["sources"][0] == "来源已失效"
    state["question_sources"]["2"] = None
    assert public(state)["sources"][2] == "无外部引用"


def test_current_question_never_contains_future_plan_or_private_facts():
    state = {
        "id": "s",
        "phase": "asking",
        "revision": 0,
        "history": [],
        "notice": "",
        "mode": "demo",
        "question": "current",
        "plan": ["current", "secret future question"],
        "fact": "private fact",
        "refs": [],
        "skill": {
            "id": "test",
            "name": "测试",
            "version": 1,
            "topics": [{"name": "测试设计", "anchors": ["secret anchor"]}],
        },
    }
    result = public(state)
    assert "plan" not in result and "fact" not in result and "report" not in result
    assert result["skill"] == {
        "id": "test",
        "name": "测试",
        "version": 1,
        "topics": ["测试设计"],
    }
