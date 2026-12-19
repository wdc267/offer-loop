"""Content-free structured logs, in-process metrics and an optional trace sink."""

import json
import logging
import os
import threading
import time
from collections import defaultdict
from contextlib import contextmanager

# Only explicitly safe metadata keys may enter logs or optional trace payloads.
SAFE_FIELDS = {
    "event",
    "trace_id",
    "interview_id",
    "session_id",
    "stage",
    "model",
    "status",
    "error_type",
    "from_phase",
    "to_phase",
    "revision",
    "ms",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "ok",
    "kind",
    "operation",
    "job_id",
    "draft_id",
    "error_code",
}
CONTENT_FIELDS = {
    "answer",
    "fact",
    "jd",
    "question",
    "quote",
    "feedback",
    "variant",
    "content",
    "text",
    "prompt",
    "response",
    "resume",
    "name",
    "email",
    "phone",
    "api_key",
    "key",
    "authorization",
    "password",
    "secret",
    "token",
    "headers",
    "body",
    "payload",
    "url",
}
LOGGER = logging.getLogger("offerloop.events")
REQUEST_LOGGER = logging.getLogger("offerloop.requests")
SINK = None
SINK_LOCK = threading.Lock()


def safe_fields(fields):
    """Drop content fields and normalize safe metadata for logging.

    参数：
        fields: 待写入日志或可选追踪接收器的键值对。

    返回值：
        仅包含白名单键且值已规范化、不会携带正文或密钥的字典。
    """
    clean = {}
    for key, value in fields.items():
        if key in CONTENT_FIELDS or key not in SAFE_FIELDS:
            continue
        if value is None:
            clean[key] = None
        elif isinstance(value, bool):
            clean[key] = value
        elif isinstance(value, (int, float)):
            clean[key] = value
        elif isinstance(value, str):
            if len(value) > 200 or any(ch in value for ch in "\r\n\t"):
                clean[key] = "[redacted]"
            elif value.startswith(("Bearer ", "sk-")):
                clean[key] = "[redacted]"
            else:
                clean[key] = value
        else:
            clean[key] = "[redacted]"
    return clean


def _emit_sink(payload):
    """Send already-sanitized metadata only when the explicit opt-in is enabled.

    参数：
        payload: 已经过 ``safe_fields`` 过滤的结构化事件。

    返回值：
        无。
    """
    if os.getenv("OFFERLOOP_TRACING_ENABLED") != "true":
        return
    with SINK_LOCK:
        sink = SINK
    if sink is None:
        return
    try:
        sink(dict(payload))
    except Exception as exc:
        LOGGER.warning(
            json.dumps(
                {
                    "event": "trace_sink_error",
                    "error_type": type(exc).__name__,
                },
                ensure_ascii=False,
            )
        )


def set_trace_sink(sink):
    """Register an optional trace sink such as a Langfuse adapter.

    参数：
        sink: 接收脱敏事件字典的可调用对象；传 ``None`` 可移除。

    返回值：
        无。
    """
    global SINK
    with SINK_LOCK:
        SINK = sink


def log_event(event, **fields):
    """Emit one content-free JSON event to Python logging and optional sink.

    参数：
        event: 事件名称。
        fields: 允许记录的元数据，未在白名单中的字段会被丢弃。

    返回值：
        实际写入日志的脱敏事件字典。
    """
    record = {"event": event, **safe_fields(fields)}
    LOGGER.info(json.dumps(record, ensure_ascii=False, sort_keys=True))
    _emit_sink(record)
    return record


def log_request(trace_id, status, operation, ms, interview_id=None):
    """Log one HTTP request with trace and interview correlation IDs.

    参数：
        trace_id: 当前请求的追踪 ID。
        status: HTTP 状态码。
        operation: 路由路径或资源标识。
        ms: 请求耗时（毫秒）。
        interview_id: 可从路径或查询参数得到的面试 ID，可为空。

    返回值：
        实际写入日志的脱敏事件字典。
    """
    return log_event(
        "http_request",
        trace_id=trace_id,
        status=status,
        operation=operation,
        ms=ms,
        interview_id=interview_id,
    )


def log_transition(interview_id, from_phase, to_phase, **fields):
    """Log an interview state transition without any answer or prompt text.

    参数：
        interview_id: 面试会话 ID。
        from_phase: 变更前阶段。
        to_phase: 变更后阶段。
        fields: 允许记录的附加元数据，例如 revision、stage、trace_id。

    返回值：
        实际写入日志的脱敏事件字典。
    """
    return log_event(
        "state_transition",
        interview_id=None if interview_id is None else str(interview_id),
        from_phase=from_phase,
        to_phase=to_phase,
        **fields,
    )


class Metrics:
    """Thread-safe aggregate counters, latencies and token counts."""

    def __init__(self):
        """Initialize empty aggregates."""
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        """Clear all aggregated metrics (used by tests and diagnostics)."""
        with self._lock:
            self._calls = {
                "llm": {
                    "total": 0,
                    "ok": 0,
                    "errors": 0,
                    "by_stage": {},
                    "by_error": {},
                },
                "stt": {
                    "total": 0,
                    "ok": 0,
                    "errors": 0,
                    "by_stage": {},
                    "by_error": {},
                },
                "tts": {
                    "total": 0,
                    "ok": 0,
                    "errors": 0,
                    "by_stage": {},
                    "by_error": {},
                },
            }
            self._durations = defaultdict(
                lambda: {"count": 0, "total_ms": 0.0, "max_ms": 0.0}
            )
            self._tokens = {"prompt": 0, "completion": 0, "cached": 0}

    def record(
        self,
        kind,
        stage,
        ms,
        ok=True,
        error_type=None,
        prompt_tokens=0,
        completion_tokens=0,
        cached_tokens=0,
    ):
        """Record one LLM/STT/TTS call outcome and timing.

        参数：
            kind: 调用类型，``llm``、``stt`` 或 ``tts``。
            stage: 业务阶段，例如 ``analysis`` 或 ``audio``。
            ms: 调用耗时（毫秒）。
            ok: 调用是否成功。
            error_type: 失败时的异常类名。
            prompt_tokens: 输入 token 数。
            completion_tokens: 输出 token 数。
            cached_tokens: 命中缓存的输入 token 数。

        返回值：
            无。
        """
        kind = kind if kind in self._calls else "llm"
        stage = str(stage)
        with self._lock:
            bucket = self._calls[kind]
            bucket["total"] += 1
            bucket["by_stage"][stage] = bucket["by_stage"].get(stage, 0) + 1
            if ok:
                bucket["ok"] += 1
            else:
                bucket["errors"] += 1
                label = error_type or "UnknownError"
                bucket["by_error"][label] = bucket["by_error"].get(label, 0) + 1
            duration = self._durations[f"{kind}.{stage}"]
            duration["count"] += 1
            duration["total_ms"] = round(duration["total_ms"] + float(ms), 3)
            duration["max_ms"] = max(duration["max_ms"], round(float(ms), 3))
            self._tokens["prompt"] += int(prompt_tokens or 0)
            self._tokens["completion"] += int(completion_tokens or 0)
            self._tokens["cached"] += int(cached_tokens or 0)

    def snapshot(self):
        """Return a JSON-serializable copy of current metrics.

        返回值：
            包含 calls、durations_ms 与 tokens 的字典快照。
        """
        with self._lock:
            calls = {
                "llm": {
                    **{
                        key: (dict(value) if isinstance(value, dict) else value)
                        for key, value in self._calls["llm"].items()
                    }
                },
                "stt": {
                    **{
                        key: (dict(value) if isinstance(value, dict) else value)
                        for key, value in self._calls["stt"].items()
                    }
                },
                "tts": {
                    **{
                        key: (dict(value) if isinstance(value, dict) else value)
                        for key, value in self._calls["tts"].items()
                    }
                },
            }
            return {
                "calls": calls,
                "durations_ms": {
                    key: dict(value) for key, value in self._durations.items()
                },
                "tokens": dict(self._tokens),
            }


METRICS = Metrics()


@contextmanager
def track(kind, stage, **fields):
    """Measure one external call, aggregate metrics and log safe metadata.

    参数：
        kind: 调用类型，``llm``、``stt`` 或 ``tts``。
        stage: 业务阶段。
        fields: 允许记录的附加安全字段，例如 model。

    返回值：
        上下文管理器，产出一个可在调用成功后补充 token 计数的字典。

    异常：
        原样重新抛出调用块中的异常，同时记录失败指标与错误类型。
    """
    started = time.perf_counter()
    info = {}
    try:
        yield info
    except Exception as exc:
        ms = round((time.perf_counter() - started) * 1000, 2)
        METRICS.record(
            kind,
            stage,
            ms,
            ok=False,
            error_type=type(exc).__name__,
            prompt_tokens=info.get("prompt_tokens", 0),
            completion_tokens=info.get("completion_tokens", 0),
            cached_tokens=info.get("cached_tokens", 0),
        )
        log_event(
            f"{kind}_call",
            kind=kind,
            stage=stage,
            ok=False,
            error_type=type(exc).__name__,
            ms=ms,
            **fields,
        )
        raise
    else:
        ms = round((time.perf_counter() - started) * 1000, 2)
        METRICS.record(
            kind,
            stage,
            ms,
            ok=True,
            prompt_tokens=info.get("prompt_tokens", 0),
            completion_tokens=info.get("completion_tokens", 0),
            cached_tokens=info.get("cached_tokens", 0),
        )
        log_event(
            f"{kind}_call",
            kind=kind,
            stage=stage,
            ok=True,
            ms=ms,
            prompt_tokens=info.get("prompt_tokens", 0),
            completion_tokens=info.get("completion_tokens", 0),
            cached_tokens=info.get("cached_tokens", 0),
            **fields,
        )
