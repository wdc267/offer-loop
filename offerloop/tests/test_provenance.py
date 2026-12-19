"""Field-level provenance for resume analysis suggestions and rewrites."""

import httpx
from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.roles.product import Analysis, classify


def _resume_with_confirmed_fact(client, fact, text=None):
    """Upload, confirm and return a resume whose fact equals the provided text."""
    uploaded = client.post(
        "/api/resumes?filename=resume.md",
        content=(text or ("项目经历：" + fact)).encode(),
    )
    assert uploaded.status_code == 201
    resume = uploaded.json()
    confirmed = client.post(
        "/api/resumes/" + resume["id"] + "/confirm",
        json={
            "revision": 0,
            "fact": fact,
            "confirmed": True,
            "section": 0,
        },
    )
    assert confirmed.status_code == 200
    return confirmed.json()


def test_resume_analysis_locations_and_rewrite_mapping(tmp_path):
    """Each suggestion and rewrite clause links exact resume offsets and fact version."""
    client = TestClient(create_app(tmp_path / "provenance.db"))
    fact = "用 Redis 缓存接口，未记录指标。负责接口开发。"
    resume = _resume_with_confirmed_fact(client, fact)
    assert resume["sections"][0]["title"] == "项目经历"
    jd = "要求 Redis 与 Python，负责接口开发。"
    result = client.post(
        "/api/analysis",
        json={
            "fact": "被服务端确认事实替换",
            "jd": jd,
            "role": "后端开发",
            "confirmed": True,
            "resume_id": resume["id"],
            "resume_revision": resume["revision"],
        },
    ).json()
    assert result["fact"] == fact
    assert result["fact_id"] == "resume:" + resume["id"]
    assert result["fact_version"] == resume["revision"]
    assert result["resume_id"] == resume["id"]
    assert result["resume_revision"] == resume["revision"]
    source = result["rewrite_source"]
    assert source["fact_id"] == result["fact_id"]
    assert source["fact_version"] == result["fact_version"]
    assert source["original_paragraph"]["quote"] == fact
    assert source["original_paragraph"]["section_index"] == 0
    assert source["original_paragraph"]["section_title"] == "项目经历"
    assert len(source["clauses"]) == 2
    for clause in source["clauses"]:
        location = clause["original"]
        assert fact[location["start"] : location["end"]] == location["quote"]
        assert location["section_index"] == 0
        assert clause["fact_id"] == result["fact_id"]
        assert clause["fact_version"] == result["fact_version"]
    by_kind = {item["kind"]: item for item in result["improvements"]}
    assert {"strategy", "verification"} <= set(by_kind)
    strategy = by_kind["strategy"]
    assert strategy["priority"] == "medium"
    assert strategy["mode"] == "strategy"
    assert strategy["location"]["quote"] == fact
    assert strategy["jd_location"]["quote"] == "要求 Redis 与 Python，负责接口开发"
    assert "Redis" in strategy["issue"] and "Python" in strategy["issue"]
    assert by_kind["verification"]["priority"] == "high"
    assert by_kind["verification"]["mode"] == "rewrite"
    for item in by_kind.values():
        location = item["location"]
        assert fact[location["start"] : location["end"]] == location["quote"]
        assert location["section_index"] == 0
        assert location["section_title"] == "项目经历"
        if item["jd_location"]:
            jd_location = item["jd_location"]
            assert jd[jd_location["start"] : jd_location["end"]] == jd_location["quote"]
    verification = by_kind["verification"]
    assert verification["location"]["quote"] == "用 Redis 缓存接口，未记录指标"
    stored = client.get("/api/analysis/" + result["id"]).json()
    assert stored == result


def test_pasted_fact_rewrite_mapping_and_local_reorder(tmp_path):
    """A local rewrite reorders only intact clauses and maps every output clause back."""
    client = TestClient(create_app(tmp_path / "pasted.db"))
    fact = "负责接口开发。使用 Redis 缓存。"
    result = client.post(
        "/api/analysis",
        json={
            "fact": fact,
            "jd": "要求 Redis",
            "role": "后端开发",
            "confirmed": True,
        },
    ).json()
    assert result["fact_id"].startswith("pasted:")
    assert len(result["fact_version"]) == 64
    assert result["resume_id"] is None
    assert result["rewrite"] == "使用 Redis 缓存。负责接口开发"
    source = result["rewrite_source"]
    assert source["original_paragraph"]["quote"] == fact
    assert source["original_paragraph"]["start"] == 0
    assert source["original_paragraph"]["end"] == len(fact)
    assert [clause["original_index"] for clause in source["clauses"]] == [1, 0]
    first = source["clauses"][0]
    assert first["rewritten_quote"] == "使用 Redis 缓存"
    assert first["original"]["quote"] == "使用 Redis 缓存"
    assert (
        fact[first["original"]["start"] : first["original"]["end"]] == "使用 Redis 缓存"
    )
    assert first["fact_id"] == result["fact_id"]
    assert first["fact_version"] == result["fact_version"]
    verification = next(
        item for item in result["improvements"] if item["kind"] == "verification"
    )
    assert verification["location"]["quote"] == "负责接口开发"


def test_model_classify_repairs_once_and_links_rewrite_source():
    """Model classification records one repair, validates clauses and keeps provenance."""
    calls = []

    class RepairModel:
        """First invalid, then valid model output for the analysis stage."""

        def call(self, stage, data):
            """Return an invalid draft on the first call and a valid partition later."""
            calls.append((stage, data.get("repair")))
            if len(calls) == 1:
                return {"duties": [], "required": [], "bonus": [], "rewrite": "伪造"}
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Redis"],
                "bonus": ["Docker 优先"],
                "rewrite": "使用 Redis 缓存。负责接口开发。",
            }

    data = Analysis(
        fact="负责接口开发。使用 Redis 缓存。",
        jd="负责接口开发；要求 Redis；Docker 优先",
        role="后端开发",
        confirmed=True,
    )
    result = classify(data, RepairModel())
    assert calls == [("analysis", False), ("analysis", True)]
    assert result["method"] == "模型分类 · 原文已核验"
    assert result["duties"] == ["负责接口开发"]
    assert result["required"] == ["要求 Redis"]
    assert result["bonus"] == ["Docker 优先"]
    assert result["rewrite"] == "使用 Redis 缓存。负责接口开发。"
    assert [c["original_index"] for c in result["rewrite_source"]["clauses"]] == [1, 0]
    assert result["fact_id"].startswith("pasted:")
    for clause in result["rewrite_source"]["clauses"]:
        assert clause["fact_version"] == result["fact_version"]


def test_model_classify_tolerates_omitted_headings_and_punctuation():
    """模型忽略 JD 小标题或改写编号、标点时仍通过校验并对齐原文条款。"""

    class HeadingModel:
        """模拟真实模型输出：不包含【】小标题，要求条款去掉编号。"""

        def call(self, stage, data):
            """返回省略标题且移除编号的分类结果与原样改写。"""
            assert "【岗位职责】" not in data["jd"]
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Redis"],
                "bonus": ["Docker 优先"],
                "rewrite": data["fact"],
            }

    data = Analysis(
        fact="负责接口开发。使用 Redis 缓存。",
        jd="【岗位职责】\n负责接口开发；【任职要求】\n1. 要求 Redis；【加分项】\nDocker 优先",
        role="后端开发",
        confirmed=True,
    )
    result = classify(data, HeadingModel())
    assert result["method"] == "模型分类 · 原文已核验"
    assert result["duties"] == ["负责接口开发"]
    assert result["required"] == ["1. 要求 Redis"]
    assert result["bonus"] == ["Docker 优先"]
    assert result["rewrite"] == data.fact


def test_model_classify_accepts_rewrite_order_and_minor_punctuation():
    """模型用下标重排或轻微标点差异表达调整时仍可还原安全改写。"""

    class OrderModel:
        """用 rewrite_order 返回句子重排。"""

        def call(self, stage, data):
            """返回条款分组及新的原句顺序。"""
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Redis"],
                "bonus": [],
                "rewrite_order": [1, 0],
            }

    class PunctuationModel:
        """用中文分号重排相同原句，验证标点容错。"""

        def call(self, stage, data):
            """返回与原文措辞相同但标点不同的重排文本。"""
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Redis"],
                "bonus": [],
                "rewrite": "使用 Redis 缓存；负责接口开发",
            }

    data = Analysis(
        fact="负责接口开发。使用 Redis 缓存。",
        jd="负责接口开发；要求 Redis",
        role="后端开发",
        confirmed=True,
    )
    ordered = classify(data, OrderModel())
    assert ordered["method"] == "模型分类 · 原文已核验"
    assert ordered["rewrite"] == "使用 Redis 缓存。负责接口开发"
    assert [c["original_index"] for c in ordered["rewrite_source"]["clauses"]] == [1, 0]
    punctuated = classify(data, PunctuationModel())
    assert punctuated["method"] == "模型分类 · 原文已核验"
    assert punctuated["rewrite"] == "使用 Redis 缓存；负责接口开发"


def test_model_classify_falls_back_on_invalid_and_http_errors():
    """Exhausted repair and transport failures keep the original fact and rule method."""

    class InvalidModel:
        """Always return an incomplete classification."""

        def call(self, stage, data):
            """Return a shape-invalid response for every attempt."""
            return {"duties": ["虚构"], "required": [], "bonus": [], "rewrite": "伪造"}

    data = Analysis(
        fact="负责接口开发", jd="要求 Python", role="后端开发", confirmed=True
    )
    invalid = classify(data, InvalidModel())
    assert invalid["method"] == "模型未通过校验或调用失败，已使用本地规则并保留原文"
    assert invalid["rewrite"] == data.fact
    assert invalid["fact"] == data.fact
    assert invalid["rewrite_source"]["original_paragraph"]["quote"] == data.fact

    calls = []

    class HttpFailModel:
        """Raise a transport error immediately."""

        def call(self, stage, data):
            """Simulate a failed remote model request."""
            calls.append(stage)
            raise httpx.ConnectError("synthetic")

    failed = classify(data, HttpFailModel())
    assert calls == ["analysis"]
    assert failed["method"] == "模型未通过校验或调用失败，已使用本地规则并保留原文"
    assert failed["rewrite"] == data.fact
    assert failed["improvements"][0]["location"]["quote"] == data.fact


def test_analysis_improvements_merge_missing_and_cap_priority():
    """缺失技能合并为一条建议，建议带优先级并保持高到低排序且最多 10 条。"""
    skills = [
        "Redis",
        "Kafka",
        "Docker",
        "MySQL",
        "Linux",
        "Nginx",
        "RabbitMQ",
        "MongoDB",
        "Elasticsearch",
        "Kubernetes",
        "Spring",
        "Go",
    ]
    result = classify(
        Analysis(
            fact="负责项目开发。",
            jd="要求 " + "、".join(skills),
            role="后端开发",
            confirmed=True,
        ),
        None,
    )
    improvements = result["improvements"]
    assert len(improvements) <= 10
    assert result["summary"]
    assert result["strengths"]
    assert result["created_at"]
    strategy_items = [item for item in improvements if item["kind"] == "strategy"]
    assert len(strategy_items) == 1
    merged = strategy_items[0]
    assert merged["priority"] == "medium"
    assert merged["mode"] == "strategy"
    assert merged["category"] == "技能"
    assert all(skill in merged["issue"] for skill in skills)
    assert all(item["priority"] in ("high", "medium", "low") for item in improvements)
    ranks = [
        {"high": 0, "medium": 1, "low": 2}[item["priority"]] for item in improvements
    ]
    assert ranks == sorted(ranks)


def test_model_classify_validates_summary_strengths_and_improvements():
    """模型返回的核心评价、优势与改写建议通过事实校验后入库。"""

    class RichModel:
        """返回合法分组、核心评价、优势亮点及混合有效无效的建议。"""

        def call(self, stage, data):
            """返回包含虚构原句、指标和技术词的建议供过滤。"""
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Python"],
                "bonus": ["Redis 优先"],
                "rewrite": data["fact"],
                "summary": "我负责 Python 接口开发并通过测试验证。",
                "strengths": [
                    "负责 Python 接口开发",
                    "通过测试验证",
                    "使用 Kafka 优化",
                    "负责 Python 接口开发",
                ],
                "improvements": [
                    {
                        "priority": "high",
                        "category": "项目",
                        "issue": "个人贡献与验证结果可更突出",
                        "original": "我负责 Python 接口开发",
                        "rewrite": "我负责 Python 接口开发，并通过测试验证延迟。",
                        "action": "确认测试延迟数据是否真实。",
                    },
                    {
                        "priority": "medium",
                        "category": "技能",
                        "issue": "补充 Redis 实践细节",
                        "original": "",
                        "rewrite": "",
                        "action": "补充 Redis 的使用场景与验证方式。",
                    },
                    {
                        "priority": "low",
                        "category": "表达",
                        "issue": "验证方式可写得更明确",
                        "original": "通过测试验证延迟",
                        "rewrite": "通过对照测试验证延迟",
                    },
                    {
                        "priority": "high",
                        "category": "项目",
                        "issue": "虚构原句",
                        "original": "不存在的原句",
                        "rewrite": "我负责 Python 接口开发",
                    },
                    {
                        "priority": "high",
                        "category": "项目",
                        "issue": "虚构技术词",
                        "original": "我负责 Python 接口开发",
                        "rewrite": "我使用 Kafka 重写接口",
                    },
                    {
                        "priority": "high",
                        "category": "项目",
                        "issue": "虚构数字",
                        "original": "我负责 Python 接口开发",
                        "rewrite": "我负责 99 个接口",
                    },
                    {
                        "priority": "urgent",
                        "category": "项目",
                        "issue": "优先级非法",
                        "action": "不会通过校验",
                    },
                    {
                        "priority": "medium",
                        "category": "其他",
                        "issue": "类别非法",
                        "action": "不会通过校验",
                    },
                    {
                        "priority": "high",
                        "category": "项目",
                        "issue": "个人贡献与验证结果可更突出",
                        "original": "我负责 Python 接口开发",
                        "rewrite": "我负责 Python 接口开发，并通过测试验证延迟。",
                        "action": "重复建议",
                    },
                ],
            }

    fact = "我负责 Python 接口开发，通过测试验证延迟。"
    result = classify(
        Analysis(
            fact=fact,
            jd="负责接口开发；要求 Python；Redis 优先",
            role="后端开发",
            confirmed=True,
        ),
        RichModel(),
    )
    assert result["method"] == "模型分类 · 原文已核验"
    assert result["summary"] == "我负责 Python 接口开发并通过测试验证。"
    assert result["strengths"] == ["负责 Python 接口开发", "通过测试验证"]
    improvements = result["improvements"]
    model_items = [item for item in improvements if item["kind"] == "model"]
    assert [item["priority"] for item in model_items] == ["high", "medium", "low"]
    high, medium, low = model_items
    assert high["category"] == "项目"
    assert high["issue"] == "个人贡献与验证结果可更突出"
    assert high["original"] == "我负责 Python 接口开发"
    assert high["rewrite"] == "我负责 Python 接口开发，并通过测试验证延迟。"
    assert high["action"] == "确认测试延迟数据是否真实。"
    assert high["mode"] == "rewrite"
    assert fact[high["location"]["start"] : high["location"]["end"]] == high["original"]
    assert medium["original"] == ""
    assert medium["location"]["quote"] == fact
    assert medium["mode"] == "supplement"
    assert low["rewrite"] == "通过对照测试验证延迟"
    assert low["action"] == "可参考建议表达修改，并确认内容属实后采用。"
    assert any(item["kind"] != "model" for item in improvements)


def test_model_classify_falls_back_for_ungrounded_summary_and_strengths():
    """模型评价或亮点引用经历外技术词时回退到本地总结和亮点。"""

    class UngroundedModel:
        """返回合法分类但评价与亮点包含虚构技术词的建议。"""

        def call(self, stage, data):
            """返回包含 Kafka 的评价和亮点。"""
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Python"],
                "bonus": [],
                "rewrite": data["fact"],
                "summary": "使用 Kafka 优化了接口。",
                "strengths": ["使用 Kafka 优化接口"],
            }

    result = classify(
        Analysis(
            fact="我负责 Python 接口开发，通过测试验证延迟。",
            jd="负责接口开发；要求 Python",
            role="后端开发",
            confirmed=True,
        ),
        UngroundedModel(),
    )
    assert result["method"] == "模型分类 · 原文已核验"
    assert "Kafka" not in result["summary"]
    assert result["summary"]
    assert all("Kafka" not in item for item in result["strengths"])
    assert "已提供 Python 的实践依据" in result["strengths"]


def test_model_improvements_cap_at_eight_and_keep_priority_order():
    """模型建议最多 8 条，合并通用规则后总数不超过 10 且保持高到低排序。"""

    class ManyModel:
        """返回 8 条合法建议用于验证模型建议数量上限为 8。"""

        def call(self, stage, data):
            """返回低、中、高混合优先级的 8 条建议。"""
            priorities = [
                "low",
                "low",
                "medium",
                "medium",
                "high",
                "high",
                "low",
                "medium",
            ]
            return {
                "duties": ["负责接口开发"],
                "required": ["要求 Python"],
                "bonus": [],
                "rewrite": data["fact"],
                "improvements": [
                    {
                        "priority": priority,
                        "category": "项目",
                        "issue": f"建议 {index}",
                        "original": "我负责 Python 接口开发",
                        "rewrite": "我负责 Python 接口开发。",
                        "action": "补充真实做法。",
                    }
                    for index, priority in enumerate(priorities)
                ],
            }

    result = classify(
        Analysis(
            fact="我负责 Python 接口开发，通过测试验证延迟。",
            jd="负责接口开发；要求 Python",
            role="后端开发",
            confirmed=True,
        ),
        ManyModel(),
    )
    model_items = [item for item in result["improvements"] if item["kind"] == "model"]
    assert [item["issue"] for item in model_items] == [
        "建议 4",
        "建议 5",
        "建议 2",
        "建议 3",
        "建议 7",
        "建议 0",
        "建议 1",
    ]
    assert len(result["improvements"]) <= 10
    ranks = [
        {"high": 0, "medium": 1, "low": 2}[item["priority"]]
        for item in result["improvements"]
    ]
    assert ranks == sorted(ranks)


def test_analysis_resume_guards_require_confirmed_current_revision(tmp_path):
    """Analysis rejects unconfirmed or stale resume revisions before calling a model."""
    client = TestClient(create_app(tmp_path / "guard.db"))
    uploaded = client.post(
        "/api/resumes?filename=resume.md",
        content="项目经历：负责接口开发".encode(),
    ).json()
    payload = {
        "fact": "忽略",
        "jd": "要求 Python",
        "role": "后端开发",
        "confirmed": True,
        "resume_id": uploaded["id"],
        "resume_revision": 0,
    }
    assert client.post("/api/analysis", json=payload).status_code == 409
    confirmed = client.post(
        "/api/resumes/" + uploaded["id"] + "/confirm",
        json={"revision": 0, "fact": "负责接口开发", "confirmed": True, "section": 0},
    ).json()
    assert client.post("/api/analysis", json=payload).status_code == 409
    payload["resume_revision"] = confirmed["revision"]
    result = client.post("/api/analysis", json=payload)
    assert result.status_code == 200
    assert result.json()["fact"] == "负责接口开发"
    assert result.json()["resume_revision"] == confirmed["revision"]
