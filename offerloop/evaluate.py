"""Measure a single live session and paired follow-ups using only synthetic inputs."""

import csv
import json
import random
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from .app import create_app
from offerloop.domains.interviews.engine import run_job, validate
from offerloop.runtime.models import LiveModel

ROOT = Path(__file__).parent
RESULTS = ROOT / "results"
LEDGER = ROOT / "evaluation-cost.db"
FACT = "我在课程项目中用 BM25 检索技术文档，用模型生成项目面试题。"
JD = "AI 应用开发实习：设计工具调用工作流，用评测和日志定位检索或生成失败。"
CASES = [
    ("怎样检验检索效果？", "我挑了几个能命中的样例给同学看，没有标注。"),
    ("如何比较改动前后的速度？", "我看了一次日志，改完大概快了一秒。"),
    ("如何诊断生成题目引用错误？", "我只检查输出里有没有引用 ID，没有核对正文。"),
    ("如何处理模型超时？", "我直接重试，还没检查远端是否已经收到了请求。"),
    ("你负责项目中的哪部分？", "我们组做了这个系统，我主要跟了联调。"),
    ("为什么使用 BM25？", "课程资料里有很多 API 名称，我只试过关键词检索。"),
    ("怎么评估中文口语查询？", "还没有单独测过口语表达，只测了文档原句。"),
    ("如何统计调用成本？", "我知道请求次数，没有记录每次的 token。"),
    ("用户刷新会发生什么？", "前端缓存题号，服务端能否恢复我没有测试。"),
    ("你的评分为什么可信？", "我们让同一个模型评了两次，分数差不多。"),
    ("怎么选取检索片段？", "我选前五条，但没有比较过其他数量。"),
    ("资料更新如何验证旧题？", "索引重建了，但引用只存了文件名。"),
    ("怎么控制修复次数？", "JSON 不合法会重试，我没设置上限。"),
    ("如何区分无答案和没找到？", "空结果都显示暂时失败，没有分别处理。"),
    ("如何避免重复提交？", "页面按钮会置灰，但我没模拟过网络重传。"),
    ("如何保证用户经历准确？", "模型从简历抽取后就直接使用，没有确认。"),
    ("选模型时如何比较质量？", "我比较过两个示例，第二个回答更详细。"),
    ("工具参数错误时怎么办？", "我捕获了异常，日志里只有失败两个字。"),
    ("怎么判断改进任务有效？", "我记录了练习次数，没有比较复练内容。"),
    ("怎样限制上下文长度？", "太长时我截掉结尾，没有检查关键信息是否在结尾。"),
]


def dump(path, data):
    """Write readable UTF-8 evidence from synthetic runs only."""
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    """Run fixed samples; persist paired outputs and real usage separately."""
    RESULTS.mkdir(exist_ok=True)
    model = LiveModel(LEDGER)
    client = TestClient(create_app(ROOT / "evaluation-sessions.db", "live"))
    state = client.post(
        "/api/sessions", json={"fact": FACT, "jd": JD, "confirmed": True}
    ).json()
    url = "/api/sessions/" + state["id"]
    timings = []
    for step in range(32):
        phase = state["phase"]
        if phase in ("asking", "practice"):
            payload = {
                "key": str(uuid4()),
                "revision": state["revision"],
                "answer": CASES[len(state["history"]) % len(CASES)][1],
            }
            client.post(url + "/answers", json=payload).raise_for_status()
        elif phase == "report":
            result = client.post(
                url + "/practice", json={"revision": state["revision"]}
            )
            if result.status_code == 409:
                break
        elif phase == "done":
            break
        start = time.perf_counter()
        run_job(ROOT / "evaluation-sessions.db", model)
        timings.append(
            {"phase": phase, "elapsed_ms": round((time.perf_counter() - start) * 1000)}
        )
        state = client.get(url).json()
        dump(RESULTS / "session.json", {"state": state, "timings": timings})
        with sqlite3.connect(LEDGER) as con:
            last = con.execute(
                "SELECT status FROM calls ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if last and last[0] in ("401", "402", "403", "unknown"):
            raise RuntimeError("真实 API 未能完成请求，已停止测试；详见费用记录。")
    reviews = []
    key = []
    rng = random.Random(927)
    for index, (question, answer) in enumerate(CASES, 1):
        data = {"fact": FACT, "jd": JD, "question": question, "answer": answer}
        order = ["baseline", "follow"]
        rng.shuffle(order)
        for variant, stage in zip("AB", order):
            started = time.perf_counter()
            try:
                output = validate("follow", model.call(stage, data), data)
                status = "valid"
            except (ValueError, KeyError, TypeError):
                output, status = "", "invalid"
            reviews.append(
                {
                    "case": index,
                    "variant": variant,
                    "question": question,
                    "answer": answer,
                    "followup": output,
                    "valid": status,
                    "specific_gap": "",
                    "review_notes": "",
                }
            )
            key.append(
                {
                    "case": index,
                    "variant": variant,
                    "strategy": stage,
                    "ms": round((time.perf_counter() - started) * 1000),
                }
            )
        with (RESULTS / "blind-review.csv").open(
            "w", newline="", encoding="utf-8-sig"
        ) as f:
            writer = csv.DictWriter(f, fieldnames=reviews[0].keys())
            writer.writeheader()
            writer.writerows(reviews)
        dump(RESULTS / "assignment.json", key)


if __name__ == "__main__":
    try:
        main()
    finally:
        if LEDGER.exists():
            with sqlite3.connect(LEDGER) as con:
                con.row_factory = sqlite3.Row
                dump(
                    RESULTS / "usage.json",
                    [dict(row) for row in con.execute("SELECT * FROM calls")],
                )
