"""Authenticated materials and read-back of completed practice.

출처: README.md "팀 계정으로 연습 기록 보관하기", PR #11 리뷰 반영.
"""
import json
import os
from dataclasses import asdict
from threading import Event, Lock
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from starlette.background import BackgroundTask
from services.history_export import pdf_report, mp4_report
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from core.archive import archive, token_hash
from services.retry_coaching import COACH_MODEL_TIMEOUT, Coach, PROMPT
from ui.models import Feedback

MAX_UPLOAD_BYTES = 20 * 1024 * 1024

router = APIRouter()
locks = [Lock() for _ in range(64)]
pending_lock = Lock()
feedback_pending: dict[tuple[str, str], Event] = {}
eval_pending: set[tuple[str, str]] = set()


def read_upload_limited(upload: UploadFile, limit: int | None = None) -> bytes:
    """업로드 파일 크기를 상한(기본 20MB)까지만 읽어 메모리를 보호한다.

    입력: upload(UploadFile), limit(선택 바이트 상한, None이면 MAX_UPLOAD_BYTES)
    출력: 업로드 바이트(상한 초과 시 413 HTTPException)
    출처: PR #11 리뷰 권장 7번.
    """
    cap = MAX_UPLOAD_BYTES if limit is None else limit
    data = upload.file.read(cap + 1)
    if len(data) > cap:
        raise HTTPException(413, "파일 크기는 20MB 이하만 업로드할 수 있습니다.")
    return data


def lock_for(sid):
    """회차 ID별 직렬화 락을 반환한다. 입력: sid / 출력: threading.Lock."""
    return locks[hash(sid) % len(locks)]


def token(request):
    """Authorization Bearer 헤더에서 토큰을 꺼낸다. 입력: Request / 출력: 토큰 문자열."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value if scheme.lower() == "bearer" else ""


def owner(request: Request):
    """요청 토큰을 검증하고 소유 계정명을 반환한다. 입력: Request / 출력: 계정명(실패 시 401/404)."""
    db = archive()
    if db is None:
        raise HTTPException(404)
    name = db.owner(token(request))
    if not name:
        raise HTTPException(401, "다시 로그인하세요.")
    return name


User = Annotated[str, Depends(owner)]


def live_access(request: Request):
    """보관 모드에서 실시간 회차 엔드포인트 접근 권한과 미종료 상태를 검사한다.

    입력: Request / 출력: 보관 모드면 계정명, 비보관 모드면 None.
    """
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
    """계정 소유의 회차 행을 검증해 반환한다. 입력: user, sid / 출력: sqlite3.Row(없으면 404)."""
    row = archive().run(user, sid)
    if not row:
        raise HTTPException(404)
    return row


def snapshot(user, sid):
    """종료된 회차의 JSON 스냅샷을 로드한다. 입력: user, sid / 출력: 스냅샷 dict(미종료 시 409)."""
    row = require_run(user, sid)
    if not row["snapshot"]:
        raise HTTPException(409, "아직 종료하지 않은 회차입니다.")
    return json.loads(row["snapshot"])


class Login(BaseModel):
    username: str
    password: str


@router.get("/features")
def features():
    """서버가 계정·기록 보관 모드(INTERVIEW_DATA_DIR)로 동작 중인지 반환한다. 입력: 없음 / 출력: {"history": bool}."""
    return {"history": archive() is not None}


@router.post("/login")
def login(body: Login):
    """계정명과 비밀번호를 검증하고 Bearer 토큰을 발급한다. 입력: Login / 출력: {"token": str}."""
    if not archive():
        raise HTTPException(404)
    session_token = archive().login(body.username, body.password)
    if not session_token:
        raise HTTPException(401, "계정명과 비밀번호를 확인하세요.")
    return {"token": session_token}


@router.post("/logout")
def logout(request: Request, user: User):
    """현재 요청의 Bearer 토큰을 폐기한다. 입력: Authorization 헤더 / 출력: {"ok": True}."""
    with archive().db() as db:
        db.execute("DELETE FROM tokens WHERE digest=?", (token_hash(token(request)),))
    return {"ok": True}


@router.get("/materials")
def materials(user: User):
    """로그인 계정이 등록한 공고·자기소개서 자료 목록을 최신순으로 조회한다. 입력: 인증 계정 / 출력: 자료 dict 목록."""
    with archive().db() as db:
        return [
            {**dict(row), "has_pdf": bool(row["has_pdf"])}
            for row in db.execute(
                "SELECT id,title,role,description,version,pdf IS NOT NULL AS has_pdf FROM materials WHERE owner=? ORDER BY rowid DESC",
                (user,),
            )
        ]


@router.post("/materials", status_code=201)
def create_material(user: User, title: Annotated[str, Form()], role: Annotated[str, Form()],
                    version: Annotated[str, Form()], description: Annotated[str, Form()] = "",
                    pdf: Annotated[UploadFile | None, File()] = None):
    """계정별 공고와 선택적 PDF(20MB 이하)를 저장한다. 입력: 폼 필드·pdf / 출력: {"id": material_id}."""
    if not all(v.strip() for v in (title, role, version)):
        raise HTTPException(422, "공고명·직무·자료 버전을 입력하세요.")
    data = read_upload_limited(pdf) if pdf else None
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
    """특정 자료로 진행해 종료한 연습 회차 요약을 최신순으로 반환한다. 입력: mid / 출력: 회차 목록."""
    if not archive().material(user, mid):
        raise HTTPException(404)
    with archive().db() as db:
        return [dict(r) for r in db.execute(
            "SELECT id,finished,json_extract(snapshot,'$.completed_questions') AS completed_questions,"
            "json_extract(snapshot,'$.total_questions') AS total_questions "
            "FROM runs WHERE material=? AND owner=? AND finished IS NOT NULL ORDER BY finished DESC,rowid DESC",
            (mid, user))]


@router.get("/history/{sid}")
def history(sid: str, user: User):
    """종료된 회차 스냅샷을 반환한다(모델 호출 없음). 입력: sid / 출력: 저장된 회차 스냅샷."""
    item = snapshot(user, sid)
    with pending_lock:
        active = {aid for s, aid in eval_pending if s == sid}
    for pair in item.get("retry_comparisons", ()):
        if pair["current_answer_id"] in active and pair.get("evaluation", {}).get("status") != "ready":
            pair["evaluation"] = {"status": "pending"}
    return item


@router.get("/history/{sid}/audio/{aid}")
def recording(sid: str, aid: str, user: User):
    """종료된 회차의 음성 답변 WAV 파일을 반환한다. 입력: sid, aid / 출력: FileResponse(audio/wav)."""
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
    """종료된 회차의 꼬리답변에 대한 온디맨드 피드백을 생성해 스냅샷에 저장한다(락 밖 모델 호출).

    입력: sid(회차 ID), aid(꼬리답변 ID) / 출력: Feedback dict.
    출처: README.md "팀 계정으로 연습 기록 보관하기", PR #11 리뷰 권장 13번.
    """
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
        confirmed_text = a["confirmed_text"]
        payload = [dict(question=c["question"], answer=c["answer"]) for c in context if c["attempt"] == a["attempt_id"]]

    key = (sid, aid)
    leader = False
    with pending_lock:
        waiter = feedback_pending.get(key)
        if waiter is None:
            waiter = Event()
            feedback_pending[key] = waiter
            leader = True
    if not leader:
        waiter.wait(timeout=COACH_MODEL_TIMEOUT + 5)
        with lock_for(sid):
            item = snapshot(user, sid)
            for f in item["feedback"]:
                if f["answer_id"] == aid:
                    return f
        raise HTTPException(503, "피드백 생성이 완료되지 않았습니다. 잠시 뒤 다시 시도하세요.")

    try:
        try:
            advice = Coach(os.getenv("OPENAI_API_KEY")).ask(
                "앞선 문답은 문맥으로만 사용하세요. 마지막 꼬리답변 자체의 연속 원문을 quote로 인용하고 "
                "그 답변의 강점과 다음에 보완할 행동 하나를 한국어로 적으세요. 이미 설명한 내용을 다시 요구하지 마세요.",
                payload,
                FollowAdvice)
            if not all(s.strip() for s in (advice.quote, advice.strength, advice.improvement)) or advice.quote not in confirmed_text:
                raise ValueError("해당 꼬리답변의 근거를 확인하지 못했습니다.")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        feedback = asdict(Feedback(answer_id=aid, **advice.model_dump()))
        with lock_for(sid):
            item = snapshot(user, sid)
            for f in item["feedback"]:
                if f["answer_id"] == aid:
                    return f
            item["feedback"].append(feedback)
            update_snapshot(user, sid, item)
        return feedback
    finally:
        with pending_lock:
            feedback_pending.pop(key, None)
            waiter.set()


def update_snapshot(user, sid, item):
    """종료 회차 스냅샷 JSON을 DB에 갱신한다. 입력: user, sid, item / 출력: 없음."""
    with archive().db() as db:
        db.execute("UPDATE runs SET snapshot=? WHERE id=? AND owner=?", (json.dumps(item, ensure_ascii=False), sid, user))


@router.post("/history/{sid}/comparisons/{aid}/evaluation")
def evaluate_history(sid: str, aid: str, user: User):
    """종료된 회차의 재연습 전후 비교 평가를 실행해 스냅샷에 저장한다(락 밖 모델 호출).

    입력: sid(회차 ID), aid(최근 완료 기본 답변 ID) / 출력: 평가 결과 dict.
    출처: docs/retry-coaching-design.md, PR #11 리뷰 권장 13번.
    """
    with lock_for(sid):
        item = snapshot(user, sid)
        pair = next((p for p in item["retry_comparisons"] if p["current_answer_id"] == aid and p.get("practice_goal")), None)
        if not pair:
            raise HTTPException(409)
        if pair.get("evaluation", {}).get("status") == "ready":
            return pair["evaluation"]
        texts = {a["answer_id"]: a["confirmed_text"] for a in item["answers"]}
        question = next(q["text"] for q in item["questions"] if q["question_id"] == pair["question_id"])
        goal = pair["practice_goal"]
        prev_id = pair["previous_answer_id"]

    key = (sid, aid)
    with pending_lock:
        if key in eval_pending:
            return {"status": "pending"}
        eval_pending.add(key)

    try:
        coach = Coach(os.getenv("OPENAI_API_KEY"))
        try:
            result = coach.evaluate(question, goal, texts[prev_id], texts[aid])
            result.update(model=coach.model, prompt_version=PROMPT, rubric_version=goal["rubric_version"])
        except ValueError as exc:
            result = dict(status="failed", reason=str(exc))
        except Exception:
            result = dict(status="failed", reason="평가 결과를 처리하지 못했습니다.")
        with lock_for(sid):
            item = snapshot(user, sid)
            target = next((p for p in item["retry_comparisons"] if p["current_answer_id"] == aid), None)
            if target is not None:
                target["evaluation"] = result
                update_snapshot(user, sid, item)
        return result
    finally:
        with pending_lock:
            eval_pending.discard(key)


@router.get("/history/{sid}/export/{kind}")
def export_history(sid: str, kind: Literal["pdf", "mp4"], user: User):
    item = snapshot(user, sid)
    filename = f"interview-{sid}.{kind}"
    headers = {"Cache-Control": "private, no-store"}
    if kind == "pdf":
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        return Response(pdf_report(item), media_type="application/pdf", headers=headers)
    store = archive()
    with store.db() as db:
        rows = db.execute("SELECT answer,file FROM recordings WHERE run=?", (sid,)).fetchall()
    folder = TemporaryDirectory()
    try:
        path = mp4_report(item, {r["answer"]: store.files / r["file"] for r in rows}, Path(folder.name))
        return FileResponse(path, filename=filename, media_type="video/mp4", headers=headers,
                            background=BackgroundTask(folder.cleanup))
    except Exception:
        folder.cleanup()
        raise
