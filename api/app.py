"""Local, single-worker HTTP API for the v2 interview session."""
from dataclasses import asdict, dataclass, field
from threading import Lock, RLock
from typing import Annotated, Literal

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ui.models import ConfirmedAnswer, SessionInput
from ui.sample_gateway import SampleSessionGateway


class StartAttempt(BaseModel):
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
    gateway: SampleSessionGateway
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
sessions: dict[str, Session] = {}


def session_for(sid):
    if sid not in sessions:
        raise HTTPException(404, "면접 회차를 찾을 수 없습니다.")
    return sessions[sid]


@app.post("/sessions", status_code=201)
def start_session(target_role: Annotated[str, Form()], job_description: Annotated[str | None, Form()] = None,
                        pdf: Annotated[UploadFile | None, File()] = None):
    if not target_role.strip():
        raise HTTPException(422, "지원 직무를 입력하세요.")
    gateway = SampleSessionGateway()
    attachment = pdf.file.read() if pdf else None
    try:
        sid = gateway.start_session(SessionInput(target_role.strip(), job_description), attachment)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    sessions[sid] = Session(gateway, attachment)
    return {"session_id": sid, "questions": gateway.list_questions(), "evidence": gateway.evidence}


@app.post("/sessions/{sid}/attempts", status_code=201)
def start_attempt(sid: str, body: StartAttempt):
    session = session_for(sid)
    with session.lock:
        ids = session.gateway.issue_ids(body.question_id)
        session.reservations[ids.answer_id] = (ids.attempt_id, body.question_id)
        return ids


@app.put("/sessions/{sid}/attempts/{tid}/answers/{aid}")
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


@app.post("/sessions/{sid}/attempts/{tid}/answers/{aid}/assessment")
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


@app.patch("/sessions/{sid}/attempts/{tid}")
def change_state(sid: str, tid: str, body: ChangeState):
    session = session_for(sid)
    with session.lock:
        session.check(tid, body.parent_answer_id)
        try:
            slot = session.gateway.session.choose_follow_up(body.parent_answer_id, "skip" if body.status == "paused" else "continue")
        except (KeyError, ValueError) as exc:
            raise HTTPException(409, "현재 대기 중인 꼬리질문을 확인하세요.") from exc
        return {"status": body.status, "pending": slot}


@app.get("/sessions/{sid}/result")
def result(sid: str):
    session = session_for(sid)
    with session.lock:
        gateway = session.gateway
        return {**asdict(gateway.get_result()), "answers": gateway.list_answers(), "feedback": gateway.get_feedback()}
