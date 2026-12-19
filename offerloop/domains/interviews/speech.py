"""Turn-based audio adapter: confirmed text alone enters interview state."""

import io
import os
import wave
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from offerloop.infrastructure.storage import connect, load
from offerloop.runtime.observability import track


class SpeechProvider:
    @property
    def configured(self):
        return os.getenv("OFFERLOOP_SPEECH_ENABLED") == "true" and bool(
            os.getenv("OFFERLOOP_SPEECH_KEY")
        )

    def call(self, stage, content):
        """Transcribe audio or synthesize speech; never log audio or text content."""
        with track(stage, "audio"):
            if not self.configured:
                raise RuntimeError("平台语音服务未启用，请使用文字作答")
            base = os.getenv(
                "OFFERLOOP_SPEECH_BASE_URL", "https://api.openai.com/v1"
            ).rstrip("/")
            if not base.startswith("https://"):
                raise RuntimeError("语音服务必须使用 HTTPS")
            headers = {"Authorization": "Bearer " + os.environ["OFFERLOOP_SPEECH_KEY"]}
            if stage == "stt":
                response = httpx.post(
                    base + "/audio/transcriptions",
                    headers=headers,
                    data={
                        "model": os.getenv("OFFERLOOP_STT_MODEL", "whisper-1"),
                        "language": "zh",
                    },
                    files={"file": ("answer.wav", content, "audio/wav")},
                    timeout=25,
                    follow_redirects=False,
                )
                response.raise_for_status()
                return response.json()["text"]
            response = httpx.post(
                base + "/audio/speech",
                headers=headers,
                json={
                    "model": os.getenv("OFFERLOOP_TTS_MODEL", "tts-1"),
                    "voice": "alloy",
                    "input": content,
                    "response_format": "mp3",
                },
                timeout=25,
                follow_redirects=False,
            )
            response.raise_for_status()
            if len(response.content) > 6 * 1024**2:
                raise ValueError("audio_too_large")
            return response.content


class AudioRequest(BaseModel):
    session_id: UUID
    revision: int = Field(ge=0)


def speech_routes(db, provider=None):
    provider = provider or SpeechProvider()
    routes = APIRouter(prefix="/api/speech")

    @routes.get("")
    def capabilities():
        return {
            "available": provider.configured,
            "max_seconds": 60,
            "format": "wav",
            "notice": "录音仅用于本轮转写，不持久保存；需核对文字后提交",
        }

    def current(sid, revision):
        with connect(db) as con:
            if con.execute(
                "SELECT 1 FROM archived_sessions WHERE id=? AND active=1", (str(sid),)
            ).fetchone():
                raise HTTPException(410, "面试已归档，可从回收站恢复")
            try:
                state = load(con, str(sid))
            except KeyError:
                raise HTTPException(404, "面试不存在") from None
        if state["revision"] != revision or state["phase"] not in (
            "asking",
            "practice",
        ):
            raise HTTPException(409, "题目或状态已变化，请重新录音")
        return state

    @routes.post("/transcribe")
    async def transcribe(request: Request, session_id: UUID, revision: int):
        current(session_id, revision)
        if not provider.configured:
            raise HTTPException(503, "平台语音服务未启用，请使用文字作答")
        raw = bytearray()
        async for part in request.stream():
            if len(raw) + len(part) > 6 * 1024**2:
                raise HTTPException(413, "录音最大 6 MiB")
            raw.extend(part)
        try:
            with wave.open(io.BytesIO(raw)) as audio:
                if (
                    audio.getnchannels() not in (1, 2)
                    or audio.getsampwidth() != 2
                    or not 8000 <= audio.getframerate() <= 48000
                    or not 0 < audio.getnframes() / audio.getframerate() <= 60
                    or len(audio.readframes(audio.getnframes()))
                    < audio.getnframes() * audio.getnchannels() * 2
                ):
                    raise ValueError()
        except (ValueError, EOFError, wave.Error):
            raise HTTPException(422, "需要完整的 PCM16 WAV 录音，最长 60 秒") from None
        try:
            from starlette.concurrency import run_in_threadpool

            text = await run_in_threadpool(provider.call, "stt", bytes(raw))
            if not isinstance(text, str) or not text.strip() or len(text) > 2000:
                raise ValueError()
        except (RuntimeError, ValueError, KeyError, httpx.HTTPError):
            raise HTTPException(
                502, "转写失败，原回答未改变，请重试或输入文字"
            ) from None
        current(session_id, revision)
        return {"text": text, "requires_confirmation": True, "revision": revision}

    @routes.post("/synthesize")
    def synthesize(request: AudioRequest):
        state = current(request.session_id, request.revision)
        if not provider.configured:
            raise HTTPException(503, "平台语音服务未启用，请阅读题目")
        try:
            audio = provider.call("tts", state["question"])
        except (RuntimeError, ValueError, httpx.HTTPError):
            raise HTTPException(502, "播报失败，请阅读题目") from None
        current(request.session_id, request.revision)
        return Response(
            audio, media_type="audio/mpeg", headers={"Cache-Control": "no-store"}
        )

    return routes
