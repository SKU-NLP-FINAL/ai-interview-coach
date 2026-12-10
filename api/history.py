"""Authenticated materials and read-back of completed practice."""
import json
import os
from dataclasses import asdict
from threading import Lock
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from core.archive import archive, token_hash
from services.retry_coaching import Coach, PROMPT
from ui.models import Feedback

router = APIRouter()
locks = [Lock() for _ in range(64)]


def lock_for(sid):
    return locks[hash(sid) % len(locks)]


def token(request):
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value if scheme.lower() == "bearer" else ""


def owner(request: Request):
    db = archive()
    if db is None:
        raise HTTPException(404)
    name = db.owner(token(request))
    if not name:
        raise HTTPException(401, "다시 로그인하세요.")
    return name


User = Annotated[str, Depends(owner)]


def live_access(request: Request):
    if archive() is None:
        return None
    name = owner(request)
    sid = request.path_params.get("sid")
    if sid:
        row = archive().run(name, sid)
        if not row:
            raise HTTPException(404)
        if row["finished"] is not None:
            raise HTTPException(409, "종료한 회차입니다. 기록에서 확인하세요.")
    return name


def require_run(user, sid):
    row = archive().run(user, sid)
    if not row:
        raise HTTPException(404)
    return row


def snapshot(user, sid):
    row = require_run(user, sid)
    if not row["snapshot"]:
        raise HTTPException(409, "아직 종료하지 않은 회차입니다.")
    return json.loads(row["snapshot"])


class Login(BaseModel):
    username: str
    password: str


@router.get("/features")
def features():
    return {"history": archive() is not None}


@router.post("/login")
def login(body: Login):
    if not archive():
        raise HTTPException(404)
    session_token = archive().login(body.username, body.password)
    if not session_token:
        raise HTTPException(401, "계정명과 비밀번호를 확인하세요.")
    return {"token": session_token}


@router.post("/logout")
def logout(request: Request, user: User):
    with archive().db() as db:
        db.execute("DELETE FROM tokens WHERE digest=?", (token_hash(token(request)),))
    return {"ok": True}


@router.get("/materials")
def materials(user: User):
    with archive().db() as db:
        return [dict(row) for row in db.execute(
            "SELECT id,title,role,description,version FROM materials WHERE owner=? ORDER BY rowid DESC", (user,))]


@router.post("/materials", status_code=201)
def create_material(user: User, title: Annotated[str, Form()], role: Annotated[str, Form()],
                    version: Annotated[str, Form()], description: Annotated[str, Form()] = "",
                    pdf: Annotated[UploadFile | None, File()] = None):
    if not all(v.strip() for v in (title, role, version)):
        raise HTTPException(422, "공고명·직무·자료 버전을 입력하세요.")
    data = pdf.file.read() if pdf else None
    if pdf and b"%PDF-" not in data[:1024]:
        raise HTTPException(422, "PDF를 확인하세요.")
    mid = uuid4().hex
    store = archive()
    file = store.save_file(data) if pdf else None
    try:
        with store.db() as db:
            db.execute("INSERT INTO materials VALUES(?,?,?,?,?,?,?)",
                       (mid, user, title.strip(), role.strip(), description, version.strip(), file))
    except Exception:
        if file:
            (store.files / file).unlink(missing_ok=True)
        raise
    return {"id": mid}


@router.get("/materials/{mid}/runs")
def runs(mid: str, user: User):
    if not archive().material(user, mid):
        raise HTTPException(404)
    with archive().db() as db:
        return [dict(r) for r in db.execute(
            "SELECT id,finished,json_extract(snapshot,'$.completed_questions') AS completed_questions "
            "FROM runs WHERE material=? AND owner=? AND finished IS NOT NULL ORDER BY finished DESC,rowid DESC",
            (mid, user))]


@router.get("/history/{sid}")
def history(sid: str, user: User):
    return snapshot(user, sid)


@router.get("/history/{sid}/audio/{aid}")
def recording(sid: str, aid: str, user: User):
    require_run(user, sid)
    with archive().db() as db:
        row = db.execute("SELECT file FROM recordings WHERE run=? AND answer=?", (sid, aid)).fetchone()
    if not row:
        raise HTTPException(404)
    return FileResponse(archive().files / row[0], media_type="audio/wav", headers={"Cache-Control": "no-store"})


class FollowAdvice(BaseModel):
    quote: str
    strength: str
    improvement: str


@router.post("/history/{sid}/answers/{aid}/feedback")
def follow_feedback(sid: str, aid: str, user: User):
    with lock_for(sid):
        item = snapshot(user, sid)
        questions = {q["question_id"]: q for q in item["questions"]}
        context = []
        for a in item["answers"]:
            q = questions[a["question_id"]]
            context.append(dict(attempt=a["attempt_id"], question=q["text"], answer=a["confirmed_text"]))
            if a["answer_id"] == aid:
                break
        else:
            raise HTTPException(404)
        if not q["follow_up_of"]:
            raise HTTPException(409, "꼬리답변을 선택하세요.")
        for f in item["feedback"]:
            if f["answer_id"] == aid:
                return f
        try:
            advice = Coach(os.getenv("OPENAI_API_KEY")).ask(
                "앞선 문답은 문맥으로만 사용하세요. 마지막 꼬리답변 자체의 연속 원문을 quote로 인용하고 "
                "그 답변의 강점과 다음에 보완할 행동 하나를 한국어로 적으세요. 이미 설명한 내용을 다시 요구하지 마세요.",
                [dict(question=c["question"], answer=c["answer"]) for c in context if c["attempt"] == a["attempt_id"]],
                FollowAdvice)
            if not all(s.strip() for s in (advice.quote, advice.strength, advice.improvement)) or advice.quote not in a["confirmed_text"]:
                raise ValueError("해당 꼬리답변의 근거를 확인하지 못했습니다.")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        feedback = asdict(Feedback(answer_id=aid, **advice.model_dump()))
        item["feedback"].append(feedback)
        update_snapshot(user, sid, item)
        return feedback


def update_snapshot(user, sid, item):
    with archive().db() as db:
        db.execute("UPDATE runs SET snapshot=? WHERE id=? AND owner=?", (json.dumps(item, ensure_ascii=False), sid, user))


@router.post("/history/{sid}/comparisons/{aid}/evaluation")
def evaluate_history(sid: str, aid: str, user: User):
    with lock_for(sid):
        item = snapshot(user, sid)
        pair = next((p for p in item["retry_comparisons"] if p["current_answer_id"] == aid and p.get("practice_goal")), None)
        if not pair:
            raise HTTPException(409)
        if pair.get("evaluation", {}).get("status") == "ready":
            return pair["evaluation"]
        texts = {a["answer_id"]: a["confirmed_text"] for a in item["answers"]}
        question = next(q["text"] for q in item["questions"] if q["question_id"] == pair["question_id"])
        coach = Coach(os.getenv("OPENAI_API_KEY"))
        goal = pair["practice_goal"]
        try:
            result = coach.evaluate(question, goal, texts[pair["previous_answer_id"]], texts[aid])
            result.update(model=coach.model, prompt_version=PROMPT, rubric_version=goal["rubric_version"])
        except ValueError as exc:
            result = dict(status="failed", reason=str(exc))
        pair["evaluation"] = result
        update_snapshot(user, sid, item)
        return result
