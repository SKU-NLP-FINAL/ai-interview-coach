"""Local, single-worker HTTP API for the v2 interview session."""
from dataclasses import asdict, dataclass, field
import logging
import os
from openai import APITimeoutError, OpenAIError
from services import portfolio, portfolio_questions
from services.b_gateway import BSessionGateway
from threading import Lock, RLock
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api.history import User, live_access, read_upload_limited, require_run, router
from core.archive import archive
from ui.models import ConfirmedAnswer, SessionInput
from ui.sample_gateway import SampleSessionGateway


class StartAttempt(BaseModel):
    source_answer_id: str | None = None
    question_id: str = Field(pattern=r"^Q(0[1-9]|10)$")


class AnswerBody(BaseModel):
    question_id: str
    input_mode: Literal["voice", "text"]
    raw_transcript: str
    confirmed_text: str
    duration_seconds: int = Field(ge=0)
    clip_id: str | None = None


class ChangeState(BaseModel):
    status: Literal["paused", "active"]
    parent_answer_id: str


@dataclass
class Session:
    gateway: SampleSessionGateway | BSessionGateway
    pdf: bytes | None
    reservations: dict = field(default_factory=dict)
    assessments: dict = field(default_factory=dict)
    pending: set = field(default_factory=set)
    lock: RLock = field(default_factory=RLock)
    assessment_lock: Lock = field(default_factory=Lock)

    def check(self, tid, aid):
        if self.reservations.get(aid, (None,))[0] != tid:
            raise HTTPException(404, "이 시도에서 발급한 답변 ID를 찾을 수 없습니다.")


app = FastAPI(title="AI 모의면접", version="2.0")
app.include_router(router)
live = APIRouter(dependencies=[Depends(live_access)])
sessions: dict[str, Session] = {}


def session_for(sid):
    if sid not in sessions:
        raise HTTPException(404, "면접 회차를 찾을 수 없습니다.")
    return sessions[sid]


@live.post("/sessions", status_code=201)
def start_session(user: Annotated[str | None, Depends(live_access)], target_role: Annotated[str, Form()] = "",
                  material_id: Annotated[str | None, Form()] = None, job_description: Annotated[str | None, Form()] = None,
                        pdf: Annotated[UploadFile | None, File()] = None):
    attachment = None
    if user:
        if not (material_id or "").strip():
            raise HTTPException(422, "연습 자료를 선택하세요.")
        material = archive().material(user, material_id)
        if not material:
            raise HTTPException(404, "연습 자료를 찾을 수 없습니다.")
        target_role, job_description = material["role"], material["description"]
        if material["pdf"]:
            attachment = (archive().files / material["pdf"]).read_bytes()
    elif pdf:
        attachment = read_upload_limited(pdf)
    if not target_role.strip():
        raise HTTPException(422, "지원 직무를 입력하세요.")
    gateway = SampleSessionGateway()
    try:
        inputs = SessionInput(target_role.strip(), job_description)
        if attachment is None:
            sid = gateway.start_session(inputs)
        else:
            if b"%PDF-" not in attachment[:1024]:
                raise ValueError("유효한 PDF 파일을 첨부하세요.")
            api_key = os.getenv("OPENAI_API_KEY")
            if not api_key:
                raise ValueError("PDF 면접을 시작하려면 서버 API 키가 필요합니다. .env의 OPENAI_API_KEY를 설정하고 서버를 다시 시작하세요.")
            deadline = portfolio.monotonic() + 90
            try:
                pages = portfolio.extract_pages(attachment)["pages"]
            except Exception as exc:
                raise ValueError("PDF 파일을 읽을 수 없습니다.") from exc
            try:
                evidence = portfolio.extract_evidence(pages, deadline=min(deadline, portfolio.monotonic() + 50))
            except APITimeoutError as exc:
                raise ValueError("PDF 근거 추출 시간이 초과되었습니다. 잠시 뒤 다시 시도하세요.") from exc
            except OpenAIError as exc:
                raise ValueError("PDF 근거 추출 요청에 실패했습니다.") from exc
            if not evidence:
                raise ValueError("PDF에서 인용할 근거를 찾지 못했습니다.")
            custom, _ = portfolio_questions.generate_questions(
                attachment, inputs.target_role, job_description, api_key, verified=evidence, timeout=portfolio.remaining_seconds(deadline)
            )
            portfolio.remaining_seconds(deadline)
            gateway = BSessionGateway(evidence, gateway.phrases, api_key=api_key)
            sid = gateway.start_session(inputs, custom)
    except ValueError as exc:
        logging.getLogger(__name__).warning("세션 시작 거부 · %s", exc)
        raise HTTPException(422, str(exc)) from exc
    if user:
        with archive().db() as db:
            db.execute("INSERT INTO runs(id,owner,material) VALUES(?,?,?)", (sid, user, material_id))
    sessions[sid] = Session(gateway, attachment, lock=gateway.session_lock)
    return {"session_id": sid, "questions": gateway.list_questions(), "evidence": gateway.evidence, "sample_mode": attachment is None}


@live.post("/sessions/{sid}/attempts", status_code=201)
def start_attempt(sid: str, body: StartAttempt):
    session = session_for(sid)
    try:
        ids = session.gateway.issue_ids(body.question_id, body.source_answer_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    with session.lock:
        session.reservations[ids.answer_id] = (ids.attempt_id, body.question_id)
    return ids


@live.put("/sessions/{sid}/attempts/{tid}/answers/{aid}")
def confirm(sid: str, tid: str, aid: str, body: AnswerBody):
    session = session_for(sid)
    with session.lock:
        session.check(tid, aid)
        if session.reservations[aid][1] != body.question_id:
            raise HTTPException(409, "질문과 답변 ID가 일치하지 않습니다.")
        try:
            saved = session.gateway.submit_answer(ConfirmedAnswer(attempt_id=tid, answer_id=aid, **body.model_dump()))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"saved": saved}


@live.post("/sessions/{sid}/attempts/{tid}/answers/{aid}/assessment")
def assess(sid: str, tid: str, aid: str):
    session = session_for(sid)
    with session.assessment_lock:
        session.check(tid, aid)
        if aid in session.assessments:
            return session.assessments[aid]
        if aid in session.pending:
            return JSONResponse({"status": "processing"}, status_code=202, headers={"Retry-After": "1"})
        session.pending.add(aid)
    try:
        with session.lock:
            gateway = session.gateway
            if not any(a.answer_id == aid for a in gateway.list_answers()):
                raise HTTPException(409, "답변을 먼저 확정하세요.")
            question = gateway.next_follow_up(aid)
            next_slot = None
            if question:
                ids = gateway.issue_ids(question.question_id)
                session.reservations[ids.answer_id] = (tid, question.question_id)
                next_slot = asdict(ids)
            records = gateway.session.records()
            decision = next((a for a in records["assessments"] if a["answer_id"] == aid), {})
            attempt = next(a for a in records["attempts"] if a["attempt_id"] == tid)
            result = dict(answer_id=aid, attempt_id=tid, status=attempt["status"], end_reason=attempt["end_reason"],
                          is_sufficient=decision.get("is_sufficient"), reason=decision.get("reason"),
                          next_question=asdict(question) if question else None, next_slot=next_slot,
                          progress=asdict(gateway.get_result()))
        with session.assessment_lock:
            session.assessments[aid] = result
        return result
    finally:
        with session.assessment_lock:
            session.pending.discard(aid)


@live.patch("/sessions/{sid}/attempts/{tid}")
def change_state(sid: str, tid: str, body: ChangeState):
    session = session_for(sid)
    with session.lock:
        session.check(tid, body.parent_answer_id)
        try:
            slot = session.gateway.session.choose_follow_up(body.parent_answer_id, "skip" if body.status == "paused" else "continue")
        except (KeyError, ValueError) as exc:
            raise HTTPException(409, "현재 대기 중인 꼬리질문을 확인하세요.") from exc
        return {"status": body.status, "pending": slot}


@live.post("/sessions/{sid}/answers/{source}/practice-goal")
def prepare_goal(sid: str, source: str):
    session = session_for(sid)
    try:
        return session.gateway.prepare_coaching(source)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@live.delete("/sessions/{sid}")
def discard_session(sid: str, user: Annotated[str | None, Depends(live_access)]):
    existed = sessions.pop(sid, None) is not None
    if user:
        try:
            removed = archive().discard_run(user, sid)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not existed and not removed:
            raise HTTPException(404, "면접 회차를 찾을 수 없습니다.")
    elif not existed:
        raise HTTPException(404, "면접 회차를 찾을 수 없습니다.")
    return {"deleted": True}


@live.post("/sessions/{sid}/retry-comparisons/{current_answer_id}/evaluation")
def evaluate(sid: str, current_answer_id: str):
    session = session_for(sid)
    try:
        return session.gateway.evaluate(current_answer_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@live.get("/sessions/{sid}/result")
def result(sid: str):
    session = session_for(sid)
    with session.lock:
        gateway = session.gateway
        return {**asdict(gateway.get_result()), "answers": gateway.list_answers(), "feedback": gateway.get_feedback(),
                "follow_up_texts": {q["question_id"]: q["text"] for q in gateway.session.records()["questions"]}}


@app.put("/sessions/{sid}/audio/{aid}")
def upload_audio(sid: str, aid: str, user: User, clip: Annotated[UploadFile, File()]):
    require_run(user, sid)
    session = session_for(sid)
    data = read_upload_limited(clip)
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise HTTPException(422, "WAV 녹음을 확인하세요.")
    with session.lock:
        if require_run(user, sid)["finished"] is not None:
            raise HTTPException(409)
        if not any(a.answer_id == aid and a.input_mode == "voice" for a in session.gateway.list_answers()):
            raise HTTPException(404)
        store = archive()
        with store.db() as db:
            prior = db.execute("SELECT file FROM recordings WHERE run=? AND answer=?", (sid, aid)).fetchone()
            if prior:
                if (store.files / prior[0]).read_bytes() != data:
                    raise HTTPException(409, "이미 다른 녹음이 저장되었습니다.")
            else:
                name = store.save_file(data)
                try:
                    db.execute("INSERT INTO recordings VALUES(?,?,?)", (sid, aid, name))
                    db.commit()
                except Exception:
                    (store.files / name).unlink(missing_ok=True)
                    raise
    return {"saved": True}


@app.post("/sessions/{sid}/finish")
def finish(sid: str, user: User):
    if require_run(user, sid)["finished"] is not None:
        return {"id": sid}
    session = session_for(sid)
    with session.lock:
        gateway = session.gateway
        records = gateway.session.records()
        data = {**records, **asdict(gateway.get_result()), "evidence": gateway.evidence,
                "questions": [asdict(q) for q in gateway.list_questions()] + records["questions"],
                "feedback": [asdict(f) for f in gateway.get_feedback()]}
        if any(pair.get("evaluation", {}).get("status") == "pending" for pair in data["retry_comparisons"]):
            raise HTTPException(409, "진행 중인 평가가 끝나면 다시 종료하세요.")
        try:
            archive().finish(user, sid, data)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        sessions.pop(sid, None)
    return {"id": sid}


@app.delete("/materials/{mid}")
def delete_material(mid: str, user: User):
    removed_runs = archive().delete_material(user, mid)
    if removed_runs is None:
        raise HTTPException(404, "연습 자료를 찾을 수 없습니다.")
    for sid in removed_runs:
        sessions.pop(sid, None)
    return {"deleted": True, "deleted_runs": len(removed_runs)}


app.include_router(live)
