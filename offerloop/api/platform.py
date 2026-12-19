"""Platform-owned model configuration; no browser credential management."""

import os
from pathlib import Path

from dotenv import dotenv_values
from fastapi import APIRouter


def model_key():
    """Read only server configuration, without returning secrets to clients."""
    value = os.getenv("OFFERLOOP_API_KEY")
    if value is not None:
        return value
    legacy = dotenv_values(Path(__file__).resolve().parents[2] / "mini_agent/.env")
    if (
        legacy.get("MINI_AGENT_BASE_URL", "").rstrip("/")
        in ("https://api.deepseek.com", "https://api.deepseek.com/v1")
        and legacy.get("MINI_AGENT_MODEL") == "deepseek-flash"
    ):
        return legacy.get("MINI_AGENT_API_KEY", "")
    return ""


def platform_routes(mode):
    """Expose service state, never provider credentials or configuration writes."""
    router = APIRouter(prefix="/api")

    @router.get("/settings/model")
    def settings():
        return {
            "provider": "DeepSeek",
            "model": "deepseek-flash",
            "mode": mode,
            "managed_by": "platform",
            "available": mode == "demo" or bool(model_key()),
        }

    @router.get("/health")
    def health():
        return {"status": "ok"}

    @router.get("/auth/me")
    def local_identity():
        return {"authenticated": True, "multi_user": False}

    return router
