"""Run the local demo worker with persistent session progress."""

import argparse
import os
import re
import time
from pathlib import Path

from .app import DEFAULT_DB
from offerloop.domains.interviews.engine import run_job
from offerloop.runtime.models import DemoModel, LiveModel
from offerloop.infrastructure.storage import initialize, connect
from offerloop.domains.sources.sources import run_source_job
from offerloop.runtime.observability import log_event


def main():
    """Poll and execute waiting tasks; Ctrl+C stops the worker."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--live", action="store_true", help="仅在明确允许外发输入时启用真实模型"
    )
    parser.add_argument(
        "--accounts", action="store_true", help="处理按账号隔离的任务库"
    )
    parser.add_argument("--once", action="store_true", help="执行一次领取扫描后退出")
    args = parser.parse_args()
    if args.accounts:
        root = Path(os.getenv("OFFERLOOP_DATA_DIR", str(DEFAULT_DB.parent / "users")))
        root.mkdir(parents=True, exist_ok=True)
        models = {}
        while True:
            worked = False
            for tenant in sorted(root.glob("*.db")):
                if not re.fullmatch(r"[0-9a-f-]{36}", tenant.stem):
                    continue
                try:
                    with connect(tenant) as con:
                        if not con.execute(
                            "SELECT 1 FROM sqlite_master WHERE name='jobs'"
                        ).fetchone():
                            continue
                    if tenant not in models:
                        models[tenant] = (
                            LiveModel(
                                Path(
                                    os.getenv(
                                        "OFFERLOOP_LEDGER",
                                        str(
                                            Path(__file__).with_name(
                                                "evaluation-cost.db"
                                            )
                                        ),
                                    )
                                ),
                                privacy_db=tenant,
                            )
                            if args.live
                            else DemoModel()
                        )
                    worked = (
                        run_job(tenant, models[tenant])
                        or run_source_job(tenant)
                        or worked
                    )
                except Exception as exc:
                    log_event(
                        "worker_error",
                        operation="accounts",
                        error_type=type(exc).__name__,
                    )
            if args.once:
                return
            if not worked:
                time.sleep(0.15)
    db = DEFAULT_DB.with_name("live.db") if args.live else DEFAULT_DB
    initialize(db)
    model = (
        LiveModel(
            Path(
                os.getenv(
                    "OFFERLOOP_LEDGER",
                    str(Path(__file__).with_name("evaluation-cost.db")),
                )
            ),
            privacy_db=db,
        )
        if args.live
        else DemoModel()
    )
    while True:
        try:
            worked = run_job(db, model) or run_source_job(db)
        except Exception as exc:
            log_event(
                "worker_error",
                operation="worker",
                error_type=type(exc).__name__,
            )
            worked = False
        if args.once:
            return
        if not worked:
            time.sleep(0.15)


if __name__ == "__main__":
    main()
