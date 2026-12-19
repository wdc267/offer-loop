"""Worker CLI branches for live mode, account isolation and idle sleeps."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from offerloop import worker
from offerloop.app import create_app
from offerloop.tests.test_p0_platform import PAYLOAD


def test_worker_live_once_builds_live_model_for_default_db(tmp_path, monkeypatch):
    """Explicit --live on the default worker wires the ledger and privacy database."""
    db = tmp_path / "live.db"
    ledger = tmp_path / "ledger.db"
    created = []

    class FakeLive:
        """Live model double exposing constructor arguments and demo behavior."""

        mode = "demo"

        def __init__(self, ledger, privacy_db=None):
            """Record ledger and privacy database received from the worker."""
            created.append((ledger, privacy_db))
            self.ledger = ledger
            self.privacy_db = privacy_db

        def call(self, stage, data):
            """Delegate to DemoModel so the interview can advance locally."""
            from offerloop.runtime.models import DemoModel

            return DemoModel().call(stage, data)

    monkeypatch.setattr(worker, "LiveModel", FakeLive)
    monkeypatch.setattr(worker, "DEFAULT_DB", tmp_path / "default.db")
    monkeypatch.setenv("OFFERLOOP_LEDGER", str(ledger))
    monkeypatch.setattr("sys.argv", ["worker", "--live", "--once"])
    worker.main()
    assert created == [(ledger, db)]


def test_worker_accounts_live_once_isolates_tenant_and_caches_model(
    tmp_path, monkeypatch
):
    """Account live mode passes each tenant database to the live model and runs jobs."""
    root = tmp_path / "users"
    root.mkdir()
    tenant = root / (str(uuid4()) + ".db")
    client = TestClient(create_app(tenant))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    tenant.touch(exist_ok=True)
    created = []

    class FakeLive:
        """Live model double tracking per-tenant privacy database wiring."""

        mode = "demo"

        def __init__(self, ledger, privacy_db=None):
            """Record constructor arguments for boundary assertions."""
            created.append((ledger, privacy_db))
            self.ledger = ledger
            self.privacy_db = privacy_db

        def call(self, stage, data):
            """Delegate to DemoModel to finish the tenant plan job."""
            from offerloop.runtime.models import DemoModel

            return DemoModel().call(stage, data)

    monkeypatch.setattr(worker, "LiveModel", FakeLive)
    monkeypatch.setenv("OFFERLOOP_DATA_DIR", str(root))
    monkeypatch.setenv("OFFERLOOP_LEDGER", str(tmp_path / "ledger.db"))
    monkeypatch.setattr("sys.argv", ["worker", "--accounts", "--live", "--once"])
    worker.main()
    assert created == [(tmp_path / "ledger.db", tenant)]
    assert client.get("/api/sessions/" + state["id"]).json()["phase"] == "asking"


def test_worker_idle_paths_sleep_between_scans(tmp_path, monkeypatch):
    """Both worker loops sleep briefly when no tenant or default job is available."""
    slept = []

    def stop_sleep(seconds):
        """Record the requested idle delay and abort the infinite loop."""
        slept.append(seconds)
        raise RuntimeError("stop-loop")

    monkeypatch.setattr(worker.time, "sleep", stop_sleep)
    monkeypatch.setattr(worker, "DEFAULT_DB", tmp_path / "idle.db")
    monkeypatch.setattr("sys.argv", ["worker"])
    with pytest.raises(RuntimeError, match="stop-loop"):
        worker.main()
    assert slept == [0.15]

    slept.clear()
    root = tmp_path / "empty-users"
    root.mkdir()
    monkeypatch.setenv("OFFERLOOP_DATA_DIR", str(root))
    monkeypatch.setattr("sys.argv", ["worker", "--accounts"])
    with pytest.raises(RuntimeError, match="stop-loop"):
        worker.main()
    assert slept == [0.15]
