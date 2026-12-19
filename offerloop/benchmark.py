"""Synthetic local API benchmark; no private data or paid model requests."""

import argparse
import json
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from .app import create_app
from offerloop.infrastructure.storage import connect
from offerloop.domains.roles.product import selected_refs


def measure():
    """Populate 100 documents and records, then time real API/read retrieval."""
    with tempfile.TemporaryDirectory() as folder:
        db = Path(folder) / "benchmark.db"
        client = TestClient(create_app(db))
        start = time.perf_counter()
        for i in range(100):
            result = client.post(
                "/api/documents?filename=sample" + str(i) + ".txt",
                content=("Python 接口缓存测试与恢复 " + str(i)).encode(),
            )
            assert result.status_code == 200
        upload_ms = round((time.perf_counter() - start) * 1000)
        with connect(db, True) as con:
            for i in range(100):
                state = dict(
                    id=str(uuid4()),
                    role="后端开发",
                    phase="report",
                    revision=1,
                    question="",
                    history=[
                        {"question": "验证方式？", "answer": "通过固定用例测试。"}
                    ],
                    report=[{"status": "demo", "verdict": "证据不足"}],
                    notice="",
                    mode="demo",
                    refs=[],
                )
                con.execute(
                    "INSERT INTO sessions VALUES(?,?)", (state["id"], json.dumps(state))
                )
        timings = {}
        for endpoint in ("documents", "sessions", "progress"):
            samples = []
            for _ in range(10):
                start = time.perf_counter()
                result = client.get("/api/" + endpoint)
                assert result.status_code == 200
                samples.append((time.perf_counter() - start) * 1000)
            timings[endpoint] = {
                "max_ms": round(max(samples), 2),
                "mean_ms": round(sum(samples) / len(samples), 2),
            }
        docs = client.get("/api/documents").json()
        with connect(db) as con:
            start = time.perf_counter()
            hits = selected_refs(con, [d["id"] for d in docs[:10]], "Python 缓存测试")
            retrieval_ms = round((time.perf_counter() - start) * 1000, 2)
        return {
            "synthetic": True,
            "documents": 100,
            "sessions": 100,
            "samples_per_read": 10,
            "upload_total_ms": upload_ms,
            "reads": timings,
            "selected_ten_retrieval_ms": retrieval_ms,
            "hits": len(hits),
            "scope": "单进程本机 SQLite，非并发容量或线上 SLA",
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    path = Path(parser.parse_args().output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(measure(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("Synthetic benchmark written:", path)
