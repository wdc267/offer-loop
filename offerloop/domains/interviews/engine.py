"""Bounded interview planning, decisions, scoring and task recovery."""

import time
from pathlib import Path
from uuid import uuid4

import httpx
from mini_agent.mini_agent.knowledge import KnowledgeStore

from offerloop.runtime.models import DemoModel
from offerloop.runtime.observability import log_event, log_transition
from offerloop.infrastructure.storage import connect, enqueue, load, save

MATERIALS = Path(__file__).resolve().parents[2] / "materials"
MODEL_ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    TimeoutError,
    httpx.HTTPError,
)


def references(fact, jd):
    """Snapshot only the explicitly packaged interview materials."""
    return KnowledgeStore(MATERIALS).search((fact + " " + jd)[:2000], limit=2)


def validate(stage, value, data):
    """Check shape and business constraints before accepting model output."""
    if not isinstance(value, dict):
        raise ValueError("invalid_object")
    if stage == "plan":
        items = value.get("questions")
        if (
            not isinstance(items, list)
            or not 8 <= len(items) <= 12
            or not all(isinstance(x, str) and 0 < len(x.strip()) <= 400 for x in items)
            or len(set(items)) != len(items)
        ):
            raise ValueError("invalid_plan")
        refs = {r["id"]: r for r in data.get("references", [])}
        citations = {}
        proposed = value.get("citations", {})
        if not isinstance(proposed, dict):
            raise ValueError("invalid_sources")
        for index, citation in proposed.items():
            if index not in {str(i) for i in range(len(items))} or not isinstance(
                citation, dict
            ):
                raise ValueError("invalid_index")
            if not isinstance(citation.get("id"), str) or citation["id"] not in refs:
                raise ValueError("unknown_source")
            ref = refs[citation["id"]]
            quote = citation["quote"]
            if (
                not isinstance(quote, str)
                or not quote.strip()
                or quote not in ref["content"]
            ):
                raise ValueError("invalid_source_quote")
            citations[index] = {
                "id": ref["id"],
                "version": ref["version"],
                "start": ref["content"].index(quote),
                "length": len(quote),
            }
        return {"questions": items, "citations": citations}
    if stage == "follow":
        question = value["question"]
        if not isinstance(question, str) or len(question) > 400:
            raise ValueError("invalid_question")
        return question.strip()
    if not all(
        isinstance(value.get(k), str) and 0 < len(value[k].strip()) <= 600
        for k in ("quote", "variant", "feedback")
    ):
        raise ValueError("invalid_feedback")
    if value["quote"] not in data["answer"] or value.get("verdict") not in (
        "达标",
        "证据不足",
        "待改进",
    ):
        raise ValueError("invalid_evidence")
    if data.get("question_id") and value.get("question_id") != data["question_id"]:
        raise ValueError("invalid_question_id")
    score = value.get("score")
    if (
        data.get("question_id")
        and data.get("_evaluation_mode") == "live"
        and (type(score) is not int or not 0 <= score <= 100)
    ):
        raise ValueError("invalid_score")
    result = {key: value[key] for key in ("quote", "feedback", "variant", "verdict")}
    result["score"] = score if type(score) is int and 0 <= score <= 100 else None
    return result


def generate(model, stage, data, expired=False):
    """Allow one schema repair; avoid replaying uncertain network requests."""
    if expired:
        return None
    payload = data
    for _ in range(2):
        try:
            return validate(stage, model.call(stage, payload), data)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            payload = {
                **data,
                "repair": "上次字段无效，请重新按要求输出。",
                "error_type": type(exc).__name__,
            }
        except (httpx.HTTPError, TimeoutError, RuntimeError):
            return None
    return None


def feedback(model, entry, state, expired):
    """Attach only validated quotes, preserving pending items on failure."""
    data = {
        **entry,
        "fact": state["fact"],
        "jd": state["jd"],
        "references": state["refs"],
        "_private_terms": state.get("private_terms", []),
        "skill": state.get("skill"),
        "question_id": entry.get("id"),
        "_evaluation_mode": model.mode,
        "conversation": [
            e
            for e in state.get("history", [])
            if e.get("main_index") == entry.get("main_index")
        ],
    }
    item = generate(model, "score", data, expired)
    if item is None:
        return {"status": "pending"}
    return {**item, "status": model.mode, "question_id": entry.get("id")}


def prepare_plan(model, data, expired):
    """Keep valid questions across one repair, filling only remaining gaps."""
    questions, citations = [], {}
    refs = {r["id"]: r for r in data.get("references", [])}
    if not expired:
        for attempt in range(2):
            try:
                raw = model.call(
                    "plan",
                    {**data, "repair": bool(attempt), "accepted_questions": questions},
                )
                if not isinstance(raw, dict) or not isinstance(
                    raw.get("questions"), list
                ):
                    continue
                for index, question in enumerate(raw["questions"][:12]):
                    if (
                        not isinstance(question, str)
                        or not 0 < len(question.strip()) <= 400
                        or question in questions
                    ):
                        continue
                    position = str(len(questions))
                    questions.append(question)
                    source = raw.get("citations", {})
                    source = (
                        source.get(str(index)) if isinstance(source, dict) else None
                    )
                    if (
                        isinstance(source, dict)
                        and isinstance(source.get("id"), str)
                        and source["id"] in refs
                    ):
                        ref, quote = refs[source["id"]], source.get("quote")
                        if (
                            isinstance(quote, str)
                            and quote.strip()
                            and quote in ref["content"]
                        ):
                            citations[position] = {
                                "id": ref["id"],
                                "version": ref["version"],
                                "start": ref["content"].index(quote),
                                "length": len(quote),
                            }
                    if len(questions) >= 12:
                        break
                if len(questions) >= 8:
                    return {
                        "questions": questions,
                        "citations": citations,
                        "fallback": False,
                    }
            except (ValueError, KeyError, TypeError, IndexError):
                continue
            except (httpx.HTTPError, TimeoutError, RuntimeError):
                break
    fallback = []
    for question in DemoModel().call("plan", data)["questions"]:
        if len(questions) >= 8:
            break
        if question not in questions:
            fallback.append(len(questions))
            questions.append(question)
    return {
        "questions": questions,
        "citations": citations,
        "fallback": True,
        "template_indices": fallback,
    }


def process(state, stage, model, expired, checkpoint):
    """Advance one durable operation outside of database transactions."""
    state["notice"] = ""
    if stage == "plan":
        data = {
            "fact": state["fact"],
            "jd": state["jd"],
            "references": state["refs"],
            "role": state.get("role"),
            "focus": state.get("focus"),
            "skill": state.get("skill"),
            "plan_metadata": state.get("plan_metadata"),
            "evidence_gaps": state.get("gaps", []),
            "_private_terms": state.get("private_terms", []),
        }
        plan = prepare_plan(model, data, expired)
        if plan["fallback"]:
            state["notice"] = "部分出题未完成，已保留有效题并补充固定模板题。"
        state["template_indices"] = plan.get("template_indices", [])
        state["citations"] = plan.get("citations", {})
        questions = plan["questions"]
        if model.mode == "demo" and state.get("focus"):
            questions[2] = f"针对{state['role']}的{state['focus']}，你会怎样验证方案？"
            if state.get("gaps"):
                questions[3] = (
                    f"岗位要求提到{state['gaps'][0]}，请说明你的理解或学习计划。"
                )
        state.update(plan=questions, phase="asking", question=questions[0])
    elif stage == "decision":
        last = state["history"][-1]
        question = None
        if not state["followed"] and last.get("event") != "skipped":
            question = generate(
                model,
                "follow",
                {
                    **last,
                    "fact": state["fact"],
                    "jd": state["jd"],
                    "_private_terms": state.get("private_terms", []),
                },
                expired,
            )
            if question is None:
                state["notice"] = "追问未完成，已保存回答并继续固定题目。"
        if question:
            state.update(followed=True, phase="asking", question=question)
        elif state["index"] < 4:
            state["index"] += 1
            state.update(phase="asking", question=state["plan"][state["index"]])
        else:
            state.update(phase="scoring", question="")
            return "score"
    elif stage == "score":
        for idx, entry in enumerate(state["history"]):
            if state["report"][idx]["status"] in ("new", "pending"):
                state["report"][idx] = feedback(model, entry, state, expired)
                checkpoint(state)
        state["phase"] = "report"
    elif stage == "practice_score":
        item = state["practice"]
        item["result"] = feedback(model, item, state, expired)
        state.update(phase="done", question="")
    return None


def run_job(db, model, clock=time.time):
    """Claim work; fence late results and recover expired calls without replay."""
    token = str(uuid4())
    now = clock()
    with connect(db, True) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'").fetchone():
            return False
        job = con.execute(
            "SELECT * FROM jobs WHERE lease<=? ORDER BY id LIMIT 1", (now,)
        ).fetchone()
        if job is None:
            return False
        con.execute(
            "UPDATE jobs SET lease=?,token=? WHERE id=?", (now + 65, token, job["id"])
        )
        try:
            state = load(con, job["session"])
        except KeyError:
            con.execute("UPDATE jobs SET lease=1e20 WHERE id=?", (job["id"],))
            log_event(
                "job_failed",
                interview_id=job["session"],
                stage=job["stage"],
                error_type="KeyError",
            )
            return True

    session_mode = state.get("mode")
    if session_mode == "demo" and getattr(model, "mode", None) != "demo":
        model = DemoModel()
    elif session_mode == "live" and getattr(model, "mode", None) != "live":
        with connect(db, True) as con:
            con.execute(
                "UPDATE jobs SET lease=0,token=NULL WHERE id=? AND token=?",
                (job["id"], token),
            )
        return False

    def checkpoint(current):
        """Persist completed rows and renew ownership after each assessment."""
        with connect(db, True) as con:
            changed = con.execute(
                "UPDATE jobs SET lease=? WHERE id=? AND token=? AND lease>?",
                (clock() + 65, job["id"], token, clock()),
            ).rowcount
            if not changed:
                raise LostLease()
            save(con, current)

    before_phase = state.get("phase")
    try:
        if "mode" not in state:
            state["mode"] = model.mode
        next_stage = process(state, job["stage"], model, bool(job["token"]), checkpoint)
        with connect(db, True) as con:
            if con.execute(
                "DELETE FROM jobs WHERE id=? AND token=? AND lease>?",
                (job["id"], token, clock()),
            ).rowcount:
                state["revision"] += 1
                save(con, state)
                if before_phase != state.get("phase"):
                    log_transition(
                        state["id"],
                        before_phase,
                        state.get("phase"),
                        revision=state["revision"],
                        stage=job["stage"],
                    )
                if next_stage:
                    enqueue(con, state, next_stage)
    except LostLease:
        log_event(
            "job_lost_lease",
            interview_id=job["session"],
            stage=job["stage"],
        )
    except Exception as exc:
        log_event(
            "job_failed",
            interview_id=job["session"],
            stage=job["stage"],
            error_type=type(exc).__name__,
        )
        try:
            with connect(db, True) as con:
                con.execute(
                    "UPDATE jobs SET lease=1e20 WHERE id=? AND token=?",
                    (job["id"], token),
                )
        except Exception:
            pass
    return True


class LostLease(Exception):
    """Another worker may now own this operation."""
