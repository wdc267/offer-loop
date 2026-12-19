"""P0 boundary regressions for approved sources, speech providers and HTTP guards."""

import io
import wave
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from offerloop.app import create_app
from offerloop.domains.interviews.engine import run_job
from offerloop.domains.sources.sources import approved_address, collect, run_source_job
from offerloop.domains.interviews.speech import SpeechProvider
from offerloop.infrastructure.storage import connect, load, save
from offerloop.runtime.models import DemoModel
from offerloop.tests.test_p0_platform import PAYLOAD


def _wav_audio(channels=1, width=2, rate=16000, frames=1600):
    """Create a complete PCM16 WAV fixture."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(width)
        audio.setframerate(rate)
        audio.writeframes(b"\x00" * frames * channels * width)
    return buffer.getvalue()


@pytest.mark.parametrize(
    "url",
    [
        "https://allowed.example:8443/jobs",
        "https://user:pass@allowed.example/jobs",
        "https://allowed.example/jobs#frag",
        "https://other.example/jobs",
        "https://allowed.example/jobs?query=1",
    ],
)
def test_source_address_allowlist_rejects_invalid_urls(monkeypatch, url):
    """Unapproved hosts, ports, credentials, fragments and lookup errors are refused."""
    monkeypatch.setenv("OFFERLOOP_SOURCE_HOSTS", "allowed.example")
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("1.1.1.1", 443))],
    )
    if url == "https://allowed.example/jobs?query=1":
        monkeypatch.setattr(
            "offerloop.domains.sources.sources.socket.getaddrinfo",
            lambda *a, **k: [],
        )
    with pytest.raises(ValueError):
        approved_address(url)


def test_source_ipv6_pinning_and_empty_dns(monkeypatch):
    """Public IPv6 answers are bracketed and preserved in the pinned URL."""
    monkeypatch.setenv("OFFERLOOP_SOURCE_HOSTS", "allowed.example")
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.socket.getaddrinfo",
        lambda *a, **k: [(10, 1, 6, "", ("2606:4700:4700::1111", 443, 0, 0))],
    )
    parts, pinned = approved_address("https://allowed.example/jobs?q=1")
    assert parts.hostname == "allowed.example"
    assert pinned == "https://[2606:4700:4700::1111]/jobs?q=1"
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.socket.getaddrinfo",
        lambda *a, **k: [],
    )
    with pytest.raises(ValueError):
        approved_address("https://allowed.example/jobs")
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("1.1.1.1", 443))],
    )
    _, root_pin = approved_address("https://allowed.example")
    assert root_pin == "https://1.1.1.1/"


def test_source_text_limit_and_time_budget(monkeypatch):
    """Oversize extracted text and a slow stream fail with clear value errors."""
    monkeypatch.setenv("OFFERLOOP_SOURCE_HOSTS", "allowed.example")
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.socket.getaddrinfo",
        lambda *a, **k: [(2, 1, 6, "", ("1.1.1.1", 443))],
    )
    original = httpx.Client
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.httpx.Client",
        lambda **kw: original(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(
                    200,
                    headers={"content-type": "text/plain"},
                    content=("A" * 2001).encode(),
                )
            ),
            **kw,
        ),
    )
    with pytest.raises(ValueError, match="超过 JD 限制"):
        collect("https://allowed.example/jobs")

    ticks = iter([0.0, 11.0])

    class SlowClient:
        """Context manager returning a response whose iteration checks the clock."""

        def __enter__(self):
            """Return this fake client."""
            return self

        def __exit__(self, *args):
            """Close nothing."""
            return False

        def stream(self, *args, **kwargs):
            """Return a response-like context manager for a slow chunk."""

            class SlowResponse:
                """Minimal response with headers and iterable bytes."""

                status_code = 200
                headers = {"content-type": "text/plain"}

                def __enter__(self):
                    """Return this response."""
                    return self

                def __exit__(self, *args):
                    """Close nothing."""
                    return False

                def iter_bytes(self):
                    """Yield one chunk after the simulated deadline."""
                    yield b"Python"

            return SlowResponse()

    monkeypatch.setattr(
        "offerloop.domains.sources.sources.httpx.Client", lambda **kw: SlowClient()
    )
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.time.monotonic", lambda: next(ticks)
    )
    with pytest.raises(ValueError, match="大小或时间限制"):
        collect("https://allowed.example/jobs")


def test_source_queue_limit_and_approve_existing_target(tmp_path, monkeypatch):
    """Queue limits, missing drafts and stale target revisions are rejected explicitly."""
    db = tmp_path / "sources.db"
    client = TestClient(create_app(db))
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.approved_address", lambda u: (None, None)
    )
    jobs = [
        client.post(
            "/api/sources/collect",
            json={"role": "后端", "url": "https://allowed.example/" + str(i)},
        ).json()
        for i in range(3)
    ]
    assert len(jobs) == 3
    assert (
        client.post(
            "/api/sources/collect",
            json={"role": "后端", "url": "https://allowed.example/extra"},
        ).status_code
        == 429
    )
    assert (
        client.post("/api/sources/" + str(uuid4()) + "/approve", json={}).status_code
        == 404
    )
    target = client.post("/api/targets", json={"name": "旧岗位", "jd": "旧 JD"}).json()
    first = client.post(
        "/api/sources/import",
        json={"role": "新岗位", "content": "新的 JD", "permission": True},
    ).json()
    second = client.post(
        "/api/sources/import",
        json={"role": "另一个岗位", "content": "另一份 JD", "permission": True},
    ).json()
    assert (
        client.post(
            "/api/sources/" + first["id"] + "/approve",
            json={"target_id": str(uuid4()), "revision": 0},
        ).status_code
        == 409
    )
    stale = client.post(
        "/api/sources/" + first["id"] + "/approve",
        json={"target_id": target["id"], "revision": 9},
    )
    assert stale.status_code == 409
    approved = client.post(
        "/api/sources/" + first["id"] + "/approve",
        json={"target_id": target["id"], "revision": target["revision"]},
    ).json()
    assert approved["status"] == "已启用"
    assert approved["target_id"] == target["id"]
    updated = client.get("/api/targets/" + target["id"]).json()
    assert updated["name"] == "新岗位"
    assert updated["jd"] == "新的 JD"
    assert updated["revision"] == 1
    assert (
        client.post(
            "/api/sources/" + second["id"] + "/approve",
            json={"target_id": target["id"], "revision": 0},
        ).status_code
        == 409
    )


def test_source_cancelled_job_late_error_does_not_rewrite_status(tmp_path, monkeypatch):
    """A late collection failure after cancellation leaves the cancelled job unchanged."""
    db = tmp_path / "late-error.db"
    client = TestClient(create_app(db))
    monkeypatch.setattr(
        "offerloop.domains.sources.sources.approved_address", lambda u: (None, None)
    )
    job = client.post(
        "/api/sources/collect",
        json={"role": "后端", "url": "https://allowed.example/jobs"},
    ).json()

    def cancel_then_fail(url):
        """Cancel the job while it is running, then raise a collection error."""
        client.post("/api/sources/jobs/" + job["id"] + "/cancel")
        raise ValueError("late failure")

    monkeypatch.setattr("offerloop.domains.sources.sources.collect", cancel_then_fail)
    assert run_source_job(db)
    stored = client.get("/api/sources").json()
    assert stored["drafts"] == []
    assert stored["jobs"][0]["status"] == "cancelled"


def test_speech_provider_configuration_https_and_success(monkeypatch):
    """Provider rejects disabled/insecure config and calls STT/TTS with bounded payloads."""
    for key in (
        "OFFERLOOP_SPEECH_ENABLED",
        "OFFERLOOP_SPEECH_KEY",
        "OFFERLOOP_SPEECH_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    provider = SpeechProvider()
    assert not provider.configured
    with pytest.raises(RuntimeError):
        provider.call("stt", b"audio")
    monkeypatch.setenv("OFFERLOOP_SPEECH_ENABLED", "true")
    monkeypatch.setenv("OFFERLOOP_SPEECH_KEY", "speech-secret")
    monkeypatch.setenv("OFFERLOOP_SPEECH_BASE_URL", "http://speech.example/v1")
    assert provider.configured
    with pytest.raises(RuntimeError, match="HTTPS"):
        provider.call("stt", b"audio")

    monkeypatch.setenv("OFFERLOOP_SPEECH_BASE_URL", "https://speech.example/v1/")
    seen = []

    def fake_post(url, **kwargs):
        """Capture request arguments and return valid STT or TTS responses."""
        seen.append((url, kwargs))
        if url.endswith("/audio/transcriptions"):
            return httpx.Response(
                200, request=httpx.Request("POST", url), json={"text": "转写结果"}
            )
        return httpx.Response(200, request=httpx.Request("POST", url), content=b"mp3")

    monkeypatch.setattr(httpx, "post", fake_post)
    assert provider.call("stt", b"audio-bytes") == "转写结果"
    assert provider.call("tts", "朗读文本") == b"mp3"
    assert seen[0][0] == "https://speech.example/v1/audio/transcriptions"
    assert seen[0][1]["follow_redirects"] is False
    assert seen[0][1]["headers"]["Authorization"] == "Bearer speech-secret"
    assert seen[1][0] == "https://speech.example/v1/audio/speech"
    assert seen[1][1]["json"]["input"] == "朗读文本"

    monkeypatch.setattr(
        httpx,
        "post",
        lambda url, **kw: httpx.Response(
            200, request=httpx.Request("POST", url), content=b"x" * (6 * 1024**2 + 1)
        ),
    )
    with pytest.raises(ValueError, match="audio_too_large"):
        provider.call("tts", "朗读文本")

    monkeypatch.setattr(
        httpx,
        "post",
        lambda url, **kw: httpx.Response(
            500, request=httpx.Request("POST", url), content=b"failed"
        ),
    )
    with pytest.raises(httpx.HTTPStatusError):
        provider.call("stt", b"audio")


def test_speech_routes_guards_late_state_and_failures(tmp_path):
    """Speech routes enforce session revision, provider failures and no implicit mutation."""
    db = tmp_path / "speech-routes.db"
    state = None

    class FakeSpeech:
        """Controllable speech provider for route-level failure tests."""

        configured = True
        mode = "normal"

        def call(self, stage, content):
            """Return synthetic output, raise mapped errors or mutate state late."""
            if self.mode == "key-error":
                raise KeyError("synthetic")
            if self.mode == "value-error":
                raise ValueError("bad audio")
            if self.mode == "empty":
                return "" if stage == "stt" else b"ok"
            if self.mode == "mutate":
                with connect(db, True) as con:
                    current = load(con, state["id"])
                    current["revision"] += 1
                    save(con, current)
                return "late text" if stage == "stt" else b"late-audio"
            return "转写后确认" if stage == "stt" else b"synthetic-mp3"

    provider = FakeSpeech()
    client = TestClient(create_app(db, speech=provider))
    state = client.post("/api/sessions", json=PAYLOAD).json()
    assert run_job(db, DemoModel())
    state = client.get("/api/sessions/" + state["id"]).json()
    sid = state["id"]
    revision = state["revision"]
    assert client.get("/api/speech").json()["available"] is True
    audio = _wav_audio()
    path = "/api/speech/transcribe?session_id=" + sid + "&revision=" + str(revision)
    assert client.post(path, content=_wav_audio(channels=3)).status_code == 422
    assert (
        client.post(
            "/api/speech/transcribe?session_id=" + str(uuid4()) + "&revision=0",
            content=audio,
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/speech/transcribe?session_id=" + sid + "&revision=0", content=audio
        ).status_code
        == 409
    )
    result = client.post(path, content=audio)
    assert result.status_code == 200
    assert result.json()["requires_confirmation"] is True
    assert client.get("/api/sessions/" + sid).json()["history"] == []
    assert (
        client.post(
            "/api/speech/synthesize",
            json={"session_id": sid, "revision": revision},
        ).content
        == b"synthetic-mp3"
    )
    assert client.post(path, content=b"not-audio").status_code == 422
    provider.mode = "empty"
    assert client.post(path, content=audio).status_code == 502
    provider.mode = "key-error"
    assert client.post(path, content=audio).status_code == 502
    provider.mode = "value-error"
    assert (
        client.post(
            "/api/speech/synthesize",
            json={"session_id": sid, "revision": revision},
        ).status_code
        == 502
    )
    provider.mode = "mutate"
    assert client.post(path, content=audio).status_code == 409
    state = client.get("/api/sessions/" + sid).json()
    revision = state["revision"]
    provider.mode = "mutate"
    assert (
        client.post(
            "/api/speech/synthesize",
            json={"session_id": sid, "revision": revision},
        ).status_code
        == 409
    )
    provider.mode = "normal"
    provider.configured = False
    client = TestClient(create_app(db, speech=provider))
    assert client.get("/api/speech").json()["available"] is False
    state = client.get("/api/sessions/" + sid).json()
    assert (
        client.post(
            "/api/speech/transcribe?session_id="
            + sid
            + "&revision="
            + str(state["revision"]),
            content=audio,
        ).status_code
        == 503
    )
    assert (
        client.post(
            "/api/speech/synthesize",
            json={"session_id": sid, "revision": state["revision"]},
        ).status_code
        == 503
    )
