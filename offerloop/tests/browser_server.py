"""Isolated per-test apps and a separate account gateway; synthetic data only."""

import re
import tempfile
import time
from pathlib import Path
from threading import Thread
import uvicorn
from offerloop.app import create_app
from offerloop.api.accounts import account_app
from offerloop.domains.interviews.engine import run_job
from offerloop.runtime.models import DemoModel


class IsolatedApps:
    def __init__(self, root):
        self.root = root
        self.apps = {}

    async def __call__(self, scope, receive, send):
        headers = dict(scope.get("headers", []))
        key = headers.get(b"x-offerloop-test-id", b"default").decode()
        if not re.fullmatch(r"[a-z0-9]{1,64}", key):
            key = "default"
        if key not in self.apps:
            self.apps[key] = create_app(self.root / (key + ".db"))
        await self.apps[key](scope, receive, send)


def work(root):
    while True:
        worked = False
        for db in list(root.glob("*.db")) + list((root / "accounts").glob("*.db")):
            if db.name == "accounts.db":
                continue
            worked = run_job(db, DemoModel()) or worked
        if not worked:
            time.sleep(0.05)


if __name__ == "__main__":
    root = Path(tempfile.mkdtemp())
    root.joinpath("accounts").mkdir()
    Thread(target=work, args=(root,), daemon=True).start()
    Thread(
        target=lambda: uvicorn.run(
            account_app(root / "accounts"),
            host="127.0.0.1",
            port=38180,
            log_level="error",
        ),
        daemon=True,
    ).start()
    uvicorn.run(IsolatedApps(root), port=38179)
