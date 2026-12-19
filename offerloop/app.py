"""Local HTTP entry point for the interview workspace."""

from pathlib import Path
import os
import json
import re
import time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints, model_validator

from offerloop.domains.interviews.engine import references
from offerloop.runtime.privacy import private_terms
from offerloop.runtime.observability import (
    METRICS,
    log_request,
    log_transition,
)
from offerloop.api.platform import platform_routes
from offerloop.domains.roles.product import (
    product_routes,
    selected_refs,
    DEFAULT_ROLE,
    ROLES,
    role_profiles,
)
from offerloop.domains.resumes.resumes import router, get_resume, MAX_FACT
from offerloop.infrastructure.storage import (
    connect,
    enqueue,
    initialize,
    load,
    public,
    save,
)
from offerloop.domains.roles.skills import select_skill, registry, plan_metadata
from offerloop.domains.knowledge.library import library_routes
from offerloop.domains.interviews.progress import progress_routes
from offerloop.domains.sources.sources import source_routes
from offerloop.domains.interviews.speech import speech_routes
from offerloop.domains.resumes.dossier import dossier_routes

Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]
FactText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_FACT)
]
DEFAULT_DB = Path(__file__).with_name("interviews.db")


class Profile(BaseModel):
    """User-confirmed scope of one interview."""

    fact: FactText
    jd: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    confirmed: Literal[True]
    resume_id: UUID | None = None
    resume_revision: int | None = Field(default=None, ge=0)
    role: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
    ] = DEFAULT_ROLE
    documents: list[UUID] = Field(default_factory=list, max_length=10)
    analysis_id: UUID | None = None
    practice_mode: Literal["jd", "general"] = "jd"
    start_key: UUID | None = None

    @model_validator(mode="after")
    def general_scope(self):
        if self.practice_mode == "general":
            self.jd = ""
            self.analysis_id = None
        return self


class Version(BaseModel):
    """Revision already seen by the browser."""

    revision: int = Field(ge=0)


class Answer(Version):
    """Stable request key survives a transport retry."""

    key: UUID
    answer: Text


def create_app(db=DEFAULT_DB, mode="demo", speech=None):
    """Construct the local API and serve the production Vue build."""
    initialize(db)
    api = FastAPI(title="OfferLoop")

    @api.middleware("http")
    async def trace(request, call_next):
        trace_id = uuid4().hex
        request.state.trace_id = trace_id
        started = time.monotonic()
        response = await call_next(request)
        response.headers["X-Trace-Id"] = trace_id
        interview_id = None
        match = re.search(r"/api/sessions/([0-9a-fA-F-]{36})(?:/|$)", request.url.path)
        if match:
            interview_id = match.group(1)
        elif request.query_params.get("session_id"):
            interview_id = request.query_params.get("session_id")
        operation = getattr(request.scope.get("route"), "path", "asset")
        log_request(
            trace_id,
            response.status_code,
            operation,
            round((time.monotonic() - started) * 1000),
            interview_id=interview_id,
        )
        return response

    @api.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse(
            {
                "detail": exc.detail,
                "code": "http_" + str(exc.status_code),
                "trace_id": getattr(request.state, "trace_id", None),
            },
            status_code=exc.status_code,
            headers={"Cache-Control": "no-store"},
        )

    @api.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse(
            {
                "detail": "输入格式不正确，请检查字段长度、类型和必填项",
                "code": "invalid_input",
                "trace_id": getattr(request.state, "trace_id", None),
                "fields": [
                    {"field": ".".join(map(str, e["loc"])), "type": e["type"]}
                    for e in exc.errors()
                ],
            },
            status_code=422,
            headers={"Cache-Control": "no-store"},
        )

    api.include_router(router(db))
    api.include_router(product_routes(db, mode))
    api.include_router(platform_routes(mode))
    api.include_router(library_routes(db))
    api.include_router(progress_routes(db))
    api.include_router(source_routes(db))
    api.include_router(speech_routes(db, speech))
    api.include_router(dossier_routes(db))

    @api.get("/api/skills")
    def skills():
        return [
            {
                "id": s["id"],
                "name": s["name"],
                "version": s["version"],
                "topics": [{"key": t["key"], "name": t["name"]} for t in s["topics"]],
            }
            for s in registry()
        ]

    @api.get("/api/mode")
    def mode_info():
        """Tell users before they enter any material."""
        return {"mode": mode}

    @api.get("/api/metrics")
    def metrics():
        """Expose aggregate content-free call metrics for observation."""
        return METRICS.snapshot()

    def session(con, sid):
        """Translate missing sessions into HTTP errors."""
        try:
            if con.execute(
                "SELECT 1 FROM archived_sessions WHERE id=? AND active=1", (str(sid),)
            ).fetchone():
                raise HTTPException(410, "面试已归档，可从回收站恢复")
            return load(con, str(sid))
        except KeyError:
            raise HTTPException(404, "找不到这场面试") from None

    def check(state, request, phases):
        """Reject stale tabs and out-of-order actions."""
        if state["revision"] != request.revision or state["phase"] not in phases:
            raise HTTPException(409, "面试状态已更新，请查看当前题目")

    @api.post("/api/sessions", status_code=201)
    def start(request: Profile):
        """Freeze the user's facts and retrieved evidence before planning."""
        if request.practice_mode == "jd" and not request.jd:
            raise HTTPException(422, "岗位定向练习需要 JD，或选择通用练习")
        fact = request.fact
        if request.resume_id:
            with connect(db) as con:
                resume = get_resume(con, request.resume_id)
            if not resume["confirmed"] or request.resume_revision != resume["revision"]:
                raise HTTPException(409, "请先确认当前版本的简历经历")
            fact = resume["fact"]
        state = dict(
            id=str(uuid4()),
            fact=fact,
            jd=request.jd,
            refs=references(fact, request.jd),
            resume_id=str(request.resume_id) if request.resume_id else None,
            resume_revision=request.resume_revision,
            phase="preparing",
            revision=0,
            history=[],
            report=[],
            followed=False,
            index=0,
            question="",
            mode=mode,
            notice="",
            practice_mode=request.practice_mode,
            skill=select_skill(request.role, request.jd),
        )
        state["plan_metadata"] = plan_metadata(state["skill"])
        with connect(db, True) as con:
            if request.start_key:
                existing = con.execute(
                    "SELECT session,body FROM starts WHERE key=?",
                    (str(request.start_key),),
                ).fetchone()
                if existing:
                    if existing["body"] != request.model_dump_json():
                        raise HTTPException(409, "同一开始标识已用于不同的练习资料")
                    return public(session(con, existing["session"]))
            if (
                con.execute("SELECT count(*) FROM jobs WHERE lease<1e19").fetchone()[0]
                >= 2
            ):
                raise HTTPException(429, "已有两场任务等待处理，请稍后再试")
            state["private_terms"] = sorted(private_terms(db))
            state.update(
                role=request.role, focus=ROLES.get(request.role, "按当前 JD 考察")
            )
            for profile in role_profiles(con):
                if profile["name"] == request.role:
                    state["focus"] = profile["focus"]
                    break
            if request.analysis_id:
                import json

                row = con.execute(
                    "SELECT data FROM analyses WHERE id=?", (str(request.analysis_id),)
                ).fetchone()
                analysis = json.loads(row[0]) if row else {}
                if (
                    analysis.get("role") != request.role
                    or analysis.get("jd") != request.jd
                    or fact not in (analysis.get("fact"), analysis.get("rewrite"))
                ):
                    raise HTTPException(409, "分析内容已变更，请重新分析")
                missing = analysis.get("missing", [])
                weak = analysis.get("weak", [])
                if not isinstance(missing, list) or not isinstance(weak, list):
                    raise HTTPException(409, "分析内容已变更，请重新分析")
                state["gaps"] = missing + weak
            if request.documents:
                state["refs"] = selected_refs(
                    con, request.documents, fact + " " + request.jd
                )
            save(con, state)
            enqueue(con, state, "plan")
            if request.start_key:
                con.execute(
                    "INSERT INTO starts VALUES(?,?,?)",
                    (str(request.start_key), state["id"], request.model_dump_json()),
                )
        log_transition(state["id"], "", "preparing", revision=0)
        return public(state)

    @api.post("/api/preparation")
    def preparation(request: Profile):
        """Preview scope, not future questions, answers, anchors or credentials."""
        skill = select_skill(request.role, request.jd)
        with connect(db) as con:
            sources = (
                selected_refs(con, request.documents, request.fact + " " + request.jd)
                if request.documents
                else references(request.fact, request.jd)
            )
        return {
            "role": request.role,
            "practice_mode": request.practice_mode,
            "skill": {
                "id": skill["id"],
                "version": skill["version"],
                "topics": [t["name"] for t in skill["topics"]],
            },
            "sources": [
                {"name": r["source"], "version": r["version"]} for r in sources
            ],
            "source_status": "已选授权资料" if request.documents else "内置参考资料",
            "budget": {
                "platform_total_limit_cny": 5,
                "workspace_daily_reservation_limit_cny": 1,
                "per_call_reservation_cny": 0.05,
                "analysis_max_reservation_cny": 0.1,
            },
            "notice": "通用练习不计算 JD 匹配分"
            if request.practice_mode == "general"
            else "按当前 JD 与确认经历训练",
        }

    @api.get("/api/sessions")
    def history():
        """List local practice history with per-session report coverage."""
        with connect(db) as con:
            rows = con.execute(
                "SELECT data FROM sessions WHERE id NOT IN (SELECT id FROM archived_sessions WHERE active=1) ORDER BY rowid DESC"
            )
            values = []
            for row in rows:
                item = json.loads(row[0])
                report = item.get("report", [])
                values.append(
                    dict(
                        id=item["id"],
                        role=item.get("role", DEFAULT_ROLE),
                        phase=item["phase"],
                        rounds=len(item["history"]),
                        evaluated=sum(r.get("status") == "live" for r in report),
                        gaps=sum(
                            r.get("status") == "live" and r.get("verdict") == "待改进"
                            for r in report
                        ),
                    )
                )
            return values

    @api.get("/api/sessions/{sid}")
    def read(sid: UUID):
        """Return current progress without future questions."""
        with connect(db) as con:
            return public(session(con, sid))

    @api.post("/api/sessions/{sid}/answers")
    def answer(sid: UUID, request: Answer):
        """Save an answer and queue its evaluation in one transaction."""
        with connect(db, True) as con:
            state = session(con, sid)
            args = (str(sid), str(request.key))
            existing = con.execute(
                "SELECT body FROM submissions WHERE session=? AND key=?", args
            ).fetchone()
            body = request.model_dump_json()
            if existing:
                if existing[0] != body:
                    raise HTTPException(409, "同一提交标识已用于其他内容")
                return public(state)
            check(state, request, ("asking", "practice"))
            before = state["phase"]
            main_index = (
                state["practice"].get("original", state.get("index", 0))
                if state["phase"] == "practice"
                else state.get("index", 0)
            )
            entry = {
                "question": state["question"],
                "answer": request.answer,
                "id": str(uuid4()),
                "main_index": main_index,
            }
            if state["phase"] == "practice":
                state["practice"].update(entry)
                stage, state["phase"] = "practice_score", "review"
            else:
                state.setdefault("question_sources", {})[str(len(state["history"]))] = (
                    state.get("citations", {}).get(str(state["index"]))
                    if state["question"] == state["plan"][state["index"]]
                    else None
                )
                state["history"].append(entry)
                state["report"].append({"status": "new"})
                stage, state["phase"] = "decision", "deciding"
            state["revision"] += 1
            con.execute("INSERT INTO submissions VALUES(?,?,?)", (*args, body))
            save(con, state)
            enqueue(con, state, stage)
            log_transition(
                sid, before, state["phase"], revision=state["revision"], stage=stage
            )
            return public(state)

    @api.post("/api/sessions/{sid}/practice")
    def practice(sid: UUID, request: Version):
        """Practice a specific shortcoming from an assessed answer."""
        with connect(db, True) as con:
            state = session(con, sid)
            check(state, request, ("report",))
            for idx, row in enumerate(state["report"]):
                if row["status"] in ("live", "demo") and row["verdict"] != "达标":
                    before = state["phase"]
                    state.update(
                        phase="practice",
                        question=row["variant"],
                        practice={"original": idx},
                        revision=state["revision"] + 1,
                    )
                    save(con, state)
                    log_transition(
                        sid,
                        before,
                        state["phase"],
                        revision=state["revision"],
                        stage="practice_score",
                    )
                    return public(state)
            raise HTTPException(409, "当前没有可复练的已评不足")

    @api.post("/api/sessions/{sid}/skip")
    def skip(sid: UUID, request: Version):
        """Persist an explicit skip event, never fabricate an answer or score."""
        with connect(db, True) as con:
            state = session(con, sid)
            check(state, request, ("asking",))
            index = len(state["history"])
            state.setdefault("question_sources", {})[str(index)] = (
                state.get("citations", {}).get(str(state["index"]))
                if state["question"] == state["plan"][state["index"]]
                else None
            )
            state["history"].append(
                {
                    "id": str(uuid4()),
                    "question": state["question"],
                    "answer": "",
                    "main_index": state["index"],
                    "event": "skipped",
                }
            )
            state["report"].append({"status": "skipped", "score": None})
            state.update(phase="deciding", revision=state["revision"] + 1)
            save(con, state)
            enqueue(con, state, "decision")
            log_transition(
                sid,
                "asking",
                state["phase"],
                revision=state["revision"],
                stage="decision",
            )
        return public(state)

    @api.post("/api/sessions/{sid}/retry")
    def retry(sid: UUID, request: Version):
        """Explicitly retry only pending assessments."""
        with connect(db, True) as con:
            state = session(con, sid)
            check(state, request, ("report", "done"))
            before = state["phase"]
            practice_retry = state["phase"] == "done"
            if practice_retry:
                result = (state.get("practice") or {}).get("result")
                pending = isinstance(result, dict) and result.get("status") == "pending"
            else:
                pending = any(row["status"] == "pending" for row in state["report"])
            if not pending:
                raise HTTPException(409, "没有待评项")
            state.update(
                phase="review" if practice_retry else "scoring",
                revision=state["revision"] + 1,
            )
            enqueue(con, state, "practice_score" if practice_retry else "score")
            save(con, state)
            log_transition(
                sid,
                before,
                state["phase"],
                revision=state["revision"],
                stage="practice_score" if practice_retry else "score",
            )
            return public(state)

    @api.post("/api/sessions/{sid}/{command}")
    def control(
        sid: UUID, command: Literal["pause", "resume", "finish"], request: Version
    ):
        """Apply one conditional transition and preserve original answers."""
        with connect(db, True) as con:
            state = session(con, sid)
            check(state, request, ("paused",) if command == "resume" else ("asking",))
            if command == "finish" and not state["history"]:
                raise HTTPException(409, "请至少回答一道题")
            before = state["phase"]
            state["phase"] = {
                "pause": "paused",
                "resume": "asking",
                "finish": "scoring",
            }[command]
            state["revision"] += 1
            if command == "finish":
                state["question"] = ""
                enqueue(con, state, "score")
            save(con, state)
            log_transition(
                sid,
                before,
                state["phase"],
                revision=state["revision"],
                stage="score" if command == "finish" else command,
            )
            return public(state)

    build = Path(__file__).parent / "web/dist"
    if build.is_dir():
        api.mount("/", StaticFiles(directory=build, html=True), name="web")
    return api


def live_app():
    """Use a dedicated database so demo responses never enter the live queue."""
    return create_app(DEFAULT_DB.with_name("live.db"), "live")


def multi_user_app():
    """Explicit opt-in, leaving all existing local records untouched."""
    from offerloop.api.accounts import account_app

    return account_app(
        os.getenv("OFFERLOOP_DATA_DIR", str(DEFAULT_DB.parent / "users")),
        os.getenv("OFFERLOOP_MODE", "demo"),
    )
