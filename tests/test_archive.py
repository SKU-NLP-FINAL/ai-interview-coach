from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pymupdf
import pytest
import requests
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.app import app, sessions
from api.history import FollowAdvice
from core.archive import archive, store
from services.retry_coaching import Advice, Coach, Comparison
from tests.helpers import make_wav
from ui.http_gateway import HistoryResultProvider


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("INTERVIEW_DATA_DIR", str(tmp_path))
    for user in ("alice", "bob"):
        archive().create_user(user, "demo-password")
    return TestClient(app)


def sign_in(client, user):
    response = client.post("/login", json=dict(username=user, password="demo-password"))
    return {"Authorization": "Bearer " + response.json()["token"]}


def test_archive_workflow(accounts, monkeypatch):
    client = accounts
    alice, bob = (sign_in(client, name) for name in ("alice", "bob"))
    fields = dict(title="IT 공고", role="개발", version="초안")
    mid = client.post("/materials", data=fields, headers=alice).json()["id"]
    revised = client.post("/materials", data={**fields, "version": "수정본"}, headers=alice).json()["id"]
    assert client.get("/materials", headers=bob).json() == []
    assert client.post("/sessions", data=dict(material_id=mid), headers=bob).status_code == 404
    assert client.post("/sessions", data=dict(target_role="개발")).status_code == 401
    sid = client.post("/sessions", data=dict(material_id=mid), headers=alice).json()["session_id"]
    path = "/sessions/" + sid
    def post(url, **kwargs):
        return client.post(path + url, headers=alice, **kwargs)
    base = post("/attempts", json={"question_id": "Q01"}).json()
    aid, tid = base["answer_id"], base["attempt_id"]
    answer_path = path + "/attempts/" + tid + "/answers/"
    body = dict(question_id="Q01", input_mode="voice", confirmed_text="기획을 했습니다.",
                raw_transcript="기획을 했습니다.", duration_seconds=1, clip_id="CL-" + aid)
    assert client.put(answer_path + aid, json=body, headers=alice).status_code == 200
    assert post("/finish").status_code == 409
    wav = make_wav(1)
    assert client.put(path + "/audio/" + aid, files={"clip": ("a.wav", wav)}, headers=alice).status_code == 200
    decision = client.post(answer_path + aid + "/assessment", headers=alice).json()
    follow = decision["next_slot"]["answer_id"]
    body.update(question_id=decision["next_question"]["question_id"], input_mode="text", clip_id=None,
                confirmed_text="설문을 설계했습니다.", duration_seconds=0)
    assert client.put(answer_path + follow, json=body, headers=alice).status_code == 200
    client.post(answer_path + follow + "/assessment", headers=alice).raise_for_status()
    def coach_fixture(self, prompt, payload, schema):
        if schema is Advice:
            return Advice(quote="기획", strength="경험 제시", improvement="행동 설명",
                          goal_text="본인 행동 설명", criteria=["구체적인 행동"])
        assert schema is Comparison
        def verdict(text):
            if "분석" in text:
                return dict(status="충족", evidence="분석")
            return dict(status="미충족", evidence="행동 설명 필요")
        return Comparison(conditions=[dict(id="C1", X=verdict(payload["X"]), Y=verdict(payload["Y"]))])
    monkeypatch.setattr(Coach, "ask", coach_fixture)
    second = post("/attempts", json=dict(question_id="Q01", source_answer_id=aid)).json()
    second_path = path + "/attempts/" + second["attempt_id"] + "/answers/"
    body.update(question_id="Q01", confirmed_text="응답을 분석했습니다.")
    second_answer = second_path + second["answer_id"]
    client.put(second_answer, json=body, headers=alice).raise_for_status()
    decision = client.post(second_answer + "/assessment", headers=alice).json()
    second_follow = second_path + decision["next_slot"]["answer_id"]
    body.update(question_id=decision["next_question"]["question_id"], confirmed_text="표로 확인했습니다.")
    client.put(second_follow, json=body, headers=alice).raise_for_status()
    client.post(second_follow + "/assessment", headers=alice).raise_for_status()
    assert post("/finish").json() == post("/finish").json() == {"id": sid}
    assert sid not in sessions
    store.cache_clear()
    archive_path = "/history/" + sid
    audio = archive_path + "/audio/" + aid
    for url in (archive_path, audio, path + "/result", f"/materials/{mid}/runs"):
        assert client.get(url, headers=bob).status_code == 404
    assert client.get(audio, headers=alice).content == wav
    assert client.get(f"/materials/{revised}/runs", headers=alice).json() == []
    assert len(client.get(f"/materials/{mid}/runs", headers=alice).json()) == 1
    comparison = archive_path + "/comparisons/" + second["answer_id"] + "/evaluation"
    assert client.post(comparison, headers=alice).json()["change"] == "개선"
    feedback_path = archive_path + "/answers/" + follow + "/feedback"
    def advice(self, prompt, payload, schema):
        assert len(payload) == 2 and payload[-1]["answer"] == "설문을 설계했습니다."
        return FollowAdvice(quote="설문을 설계", strength="역할 설명", improvement="설문 대상을 밝혀 주세요.")
    monkeypatch.setattr(Coach, "ask", lambda *args: FollowAdvice(quote="없는 인용", strength="강점", improvement="조언"))
    assert client.post(feedback_path, headers=alice).status_code == 422
    assert client.get(audio, headers=alice).content == wav
    monkeypatch.setattr(Coach, "ask", advice)
    assert client.post(feedback_path, headers=alice).json()["quote"] == "설문을 설계"
    client.post("/logout", headers=alice).raise_for_status()
    assert client.get(audio, headers=alice).status_code == 401
    alice = sign_in(client, "alice")
    item = client.get(archive_path, headers=alice).json()
    assert item["completed_questions"] == 1 and item["feedback"][-1]["answer_id"] == follow
    assert len(item["attempts"]) == 2 and item["retry_comparisons"][0]["evaluation"]["change"] == "개선"

    for kind in ("pdf", "mp4"):
        url = f"{archive_path}/export/{kind}"
        assert client.get(url).status_code == 401
        assert client.get(url, headers=bob).status_code == 404
        response = client.get(url, headers=alice)
        assert response.status_code == 200
        if kind == "pdf":
            with pymupdf.open(stream=response.content, filetype="pdf") as report:
                text = "".join(page.get_text() for page in report).replace(" ", "")
                assert "설문대상을밝혀주세요" in text and "개선" in text
        else:
            assert response.content[4:8] == b"ftyp"
            assert b"avc1" in response.content and b"mp4a" in response.content


def test_archive_screen(accounts, monkeypatch):
    client = accounts
    monkeypatch.setenv("INTERVIEW_API_URL", "http://testserver")
    monkeypatch.setattr("ui.http_gateway.requests.request",
                        lambda method, url, timeout, **kwargs: client.request(method, url, **kwargs))
    at = AppTest.from_file("../app.py", default_timeout=15).run()
    def button(label):
        return next(b for b in at.button if b.label == label)
    def field(label):
        return next(w for w in at.text_input if w.label == label)
    field("팀 계정").set_value("alice")
    field("비밀번호").set_value("demo-password")
    button("로그인").click().run()
    field("공고명").set_value("지원 공고")
    field("지원 직무").set_value("개발")
    button("자료 저장").click().run()
    button("이 자료로 면접 시작").click().run()
    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("내 답변").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    button("면접 종료").click().run()
    assert not at.exception and at.metric[0].value == "0 / 10"
    assert any(c.value == "피드백 미생성" for c in at.caption)
    button("내 연습 자료").click().run()
    assert any("0/10 완료" in b.label for b in at.button)
    button("로그아웃").click().run()
    assert field("팀 계정") and not at.exception


def test_archive_review_caches_wav_uses_snapshot_total_and_history_provider(accounts, monkeypatch):
    """PR #11 리뷰 2·5·11번: 복습 화면이 total_questions를 반영하고, 재실행해도 WAV GET을 반복하지 않으며,
    HistoryResultProvider가 /history 평가 경로를 호출한다."""
    client = accounts
    alice = sign_in(client, "alice")
    mid = client.post("/materials", data=dict(title="공고", role="개발", version="v1"), headers=alice).json()["id"]
    sid = client.post("/sessions", data=dict(material_id=mid), headers=alice).json()["session_id"]
    base = client.post(f"/sessions/{sid}/attempts", json={"question_id": "Q01"}, headers=alice).json()
    aid = base["answer_id"]
    client.put(
        f"/sessions/{sid}/attempts/{base['attempt_id']}/answers/{aid}",
        json=dict(question_id="Q01", input_mode="voice", confirmed_text="음성 답변",
                  raw_transcript="음성 답변", duration_seconds=1, clip_id="CL-" + aid),
        headers=alice,
    ).raise_for_status()
    wav = make_wav(1)
    client.put(f"/sessions/{sid}/audio/{aid}", files={"clip": ("a.wav", wav)}, headers=alice).raise_for_status()
    client.post(f"/sessions/{sid}/finish", headers=alice).raise_for_status()
    # total_questions가 3인 스냅샷도 /10 하드코딩 없이 표시되는지 확인한다.
    with archive().db() as db:
        snap = client.get(f"/history/{sid}", headers=alice).json()
        snap["total_questions"] = 3
        db.execute("UPDATE runs SET snapshot=? WHERE id=?", (
            __import__("json").dumps(snap, ensure_ascii=False), sid
        ))

    audio_gets = []

    def tracking_request(method, url, timeout, **kwargs):
        if method == "GET" and f"/history/{sid}/audio/" in url:
            audio_gets.append(url)
        return client.request(method, url, **kwargs)

    monkeypatch.setenv("INTERVIEW_API_URL", "http://testserver")
    monkeypatch.setattr("ui.http_gateway.requests.request", tracking_request)
    at = AppTest.from_file("../app.py", default_timeout=15).run()
    next(w for w in at.text_input if w.label == "팀 계정").set_value("alice")
    next(w for w in at.text_input if w.label == "비밀번호").set_value("demo-password")
    next(b for b in at.button if b.label == "로그인").click().run()
    assert any("0/3 완료" in b.label for b in at.button)

    next(b for b in at.button if "0/3 완료" in b.label).click().run()
    assert not at.exception and at.metric[0].value == "0 / 3"
    assert len(audio_gets) == 1
    at.run()
    at.run()
    assert len(audio_gets) == 1  # rerun 되어도 동일 WAV를 다시 GET하지 않는다

    called = []
    gw = at.session_state["gateway"]
    monkeypatch.setattr(gw, "request", lambda m, p, **kw: called.append((m, p)) or SimpleNamespace(json=lambda: {"change": "유지"}))
    assert HistoryResultProvider(gw, sid).evaluate("ans-x")["change"] == "유지"
    assert called == [("POST", f"/history/{sid}/comparisons/ans-x/evaluation")]


def test_archive_screen_handles_non_json_error_response(accounts, monkeypatch):
    """PR #11 리뷰 1번: 500/502 HTML처럼 JSON이 아닌 오류 응답에서도 Streamlit 예외로 깨지지 않는다."""
    client = accounts

    def html_502(method, url, timeout, **kwargs):
        if method == "POST" and url.endswith("/login"):
            resp = requests.Response()
            resp.status_code = 502
            resp._content = b"<html>Bad Gateway</html>"
            return resp
        return client.request(method, url, **kwargs)

    monkeypatch.setenv("INTERVIEW_API_URL", "http://testserver")
    monkeypatch.setattr("ui.http_gateway.requests.request", html_502)
    at = AppTest.from_file("../app.py", default_timeout=15).run()
    next(w for w in at.text_input if w.label == "팀 계정").set_value("alice")
    next(w for w in at.text_input if w.label == "비밀번호").set_value("demo-password")
    next(b for b in at.button if b.label == "로그인").click().run()
    assert not at.exception
    assert at.error and "입력값과 계정을 확인하세요." in at.error[0].value


def test_answer_input_upload_409_and_404_stop_infinite_retry(accounts, monkeypatch):
    """PR #11 리뷰 권장 6번: 음성 업로드가 409 또는 404로 실패하면 무한 재전송 버튼 대신 오류 안내를 표시한다."""
    client = accounts
    alice = sign_in(client, "alice")
    client.post("/materials", data=dict(title="공고", role="개발", version="v1"), headers=alice).raise_for_status()
    fail_status = [409]

    def request(method, url, timeout, **kwargs):
        if method == "PUT" and "/audio/" in url and fail_status[0] is not None:
            resp = requests.Response()
            resp.status_code = fail_status[0]
            resp._content = b'{"detail": "err"}'
            return resp
        return client.request(method, url, **kwargs)

    monkeypatch.setenv("INTERVIEW_API_URL", "http://testserver")
    monkeypatch.setattr("ui.http_gateway.requests.request", request)
    at = AppTest.from_file("../app.py", default_timeout=15).run()
    next(w for w in at.text_input if w.label == "팀 계정").set_value("alice")
    next(w for w in at.text_input if w.label == "비밀번호").set_value("demo-password")
    next(b for b in at.button if b.label == "로그인").click().run()
    next(b for b in at.button if b.label == "이 자료로 면접 시작").click().run()
    at.audio_input(key="ans_Q01_v0_audio").upload("a.wav", make_wav(1.0)).run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    assert not at.exception
    assert any("이미 종료된 회차" in e.value for e in at.error)
    assert not any(b.key == "ans_Q01_v0_retry_upload" for b in at.button)

    # 500 일시 오류 -> 재시도 버튼 표시 -> 클릭 시 404 -> 재시도 버튼 중단 확인
    at2 = AppTest.from_file("../app.py", default_timeout=15).run()
    fail_status[0] = 500
    next(w for w in at2.text_input if w.label == "팀 계정").set_value("alice")
    next(w for w in at2.text_input if w.label == "비밀번호").set_value("demo-password")
    next(b for b in at2.button if b.label == "로그인").click().run()
    next(b for b in at2.button if b.label == "이 자료로 면접 시작").click().run()
    at2.audio_input(key="ans_Q01_v0_audio").upload("a.wav", make_wav(1.0)).run()
    at2.button(key="ans_Q01_v0_confirm").click().run()
    assert any(b.key == "ans_Q01_v0_retry_upload" for b in at2.button)
    fail_status[0] = 404
    at2.button(key="ans_Q01_v0_retry_upload").click().run()
    assert any("찾을 수 없습니다" in e.value for e in at2.error)
    assert not any(b.key == "ans_Q01_v0_retry_upload" for b in at2.button)


def test_discard_session_and_abort_practice_cleans_orphan_runs(accounts, monkeypatch):
    """PR #11 리뷰 4번: DELETE /sessions/{sid} 및 화면 '연습 중단 후 내 자료로'가 미종료 회차·녹음을 정리한다."""
    client = accounts
    alice, bob = (sign_in(client, name) for name in ("alice", "bob"))
    mid = client.post("/materials", data=dict(title="공고", role="개발", version="v1"), headers=alice).json()["id"]
    sid = client.post("/sessions", data=dict(material_id=mid), headers=alice).json()["session_id"]
    base = client.post(f"/sessions/{sid}/attempts", json={"question_id": "Q01"}, headers=alice).json()
    aid = base["answer_id"]
    client.put(
        f"/sessions/{sid}/attempts/{base['attempt_id']}/answers/{aid}",
        json=dict(question_id="Q01", input_mode="voice", confirmed_text="중단될 답변",
                  raw_transcript="중단될 답변", duration_seconds=1, clip_id="CL-" + aid),
        headers=alice,
    ).raise_for_status()
    client.put(f"/sessions/{sid}/audio/{aid}", files={"clip": ("a.wav", make_wav(1))}, headers=alice).raise_for_status()
    with archive().db() as db:
        wav_file = db.execute("SELECT file FROM recordings WHERE run=? AND answer=?", (sid, aid)).fetchone()[0]
    assert (archive().files / wav_file).exists()

    # 타 계정 삭제 시도 -> 404, 데이터 보존
    assert client.delete(f"/sessions/{sid}", headers=bob).status_code == 404
    assert sid in sessions and (archive().files / wav_file).exists()

    # 본인 삭제 -> 200, 메모리·DB·디스크 모두 정리
    assert client.delete(f"/sessions/{sid}", headers=alice).json() == {"deleted": True}
    assert sid not in sessions
    assert archive().run("alice", sid) is None
    assert not (archive().files / wav_file).exists()

    # 종료된 회차 삭제 시도는 409
    fin_sid = client.post("/sessions", data=dict(material_id=mid), headers=alice).json()["session_id"]
    client.post(f"/sessions/{fin_sid}/finish", headers=alice).raise_for_status()
    assert client.delete(f"/sessions/{fin_sid}", headers=alice).status_code == 409

    # UI '연습 중단 후 내 자료로' 클릭 시 고아 회차 정리 확인
    monkeypatch.setenv("INTERVIEW_API_URL", "http://testserver")
    monkeypatch.setattr("ui.http_gateway.requests.request",
                        lambda method, url, timeout, **kwargs: client.request(method, url, **kwargs))
    at = AppTest.from_file("../app.py", default_timeout=15).run()
    next(w for w in at.text_input if w.label == "팀 계정").set_value("alice")
    next(w for w in at.text_input if w.label == "비밀번호").set_value("demo-password")
    next(b for b in at.button if b.label == "로그인").click().run()
    next(b for b in at.button if b.label == "이 자료로 면접 시작").click().run()
    ui_sid = at.session_state["session_id"]
    assert any("저장되지 않습니다" in c.value for c in at.sidebar.caption)
    next(b for b in at.sidebar.button if b.label == "연습 중단 후 내 자료로").click().run()
    assert not at.exception and at.session_state["stage"] == "library"
    assert ui_sid not in sessions and archive().run("alice", ui_sid) is None


def test_history_model_endpoints_release_run_lock_and_track_pending(accounts, monkeypatch):
    """PR #11 리뷰 권장 13번: follow_feedback·evaluate_history 모델 호출 중에도 /history/{sid} 조회가 막히지 않는다."""
    client = accounts
    alice = sign_in(client, "alice")
    mid = client.post("/materials", data=dict(title="공고", role="개발", version="v1"), headers=alice).json()["id"]
    sid = client.post("/sessions", data=dict(material_id=mid), headers=alice).json()["session_id"]
    root = f"/sessions/{sid}"
    base = client.post(f"{root}/attempts", json={"question_id": "Q01"}, headers=alice).json()
    aid = base["answer_id"]
    ap = f"{root}/attempts/{base['attempt_id']}/answers/"
    body = dict(question_id="Q01", input_mode="text", confirmed_text="기획을 맡았습니다.",
                raw_transcript="기획을 맡았습니다.", duration_seconds=0)
    client.put(ap + aid, json=body, headers=alice).raise_for_status()
    dec = client.post(ap + aid + "/assessment", headers=alice).json()
    follow = dec["next_slot"]["answer_id"]
    body.update(question_id=dec["next_question"]["question_id"], confirmed_text="설문을 설계했습니다.")
    client.put(ap + follow, json=body, headers=alice).raise_for_status()
    client.post(ap + follow + "/assessment", headers=alice).raise_for_status()

    def coach_fixture(self, prompt, payload, schema):
        assert schema is Advice
        return Advice(quote="기획", strength="경험", improvement="행동",
                      goal_text="본인 행동 설명", criteria=["구체적 행동"])

    monkeypatch.setattr(Coach, "ask", coach_fixture)
    second = client.post(f"{root}/attempts", json=dict(question_id="Q01", source_answer_id=aid), headers=alice).json()
    sp = f"{root}/attempts/{second['attempt_id']}/answers/"
    body.update(question_id="Q01", confirmed_text="응답을 분석했습니다.")
    client.put(sp + second["answer_id"], json=body, headers=alice).raise_for_status()
    dec2 = client.post(sp + second["answer_id"] + "/assessment", headers=alice).json()
    body.update(question_id=dec2["next_question"]["question_id"], confirmed_text="표로 확인했습니다.")
    client.put(sp + dec2["next_slot"]["answer_id"], json=body, headers=alice).raise_for_status()
    client.post(sp + dec2["next_slot"]["answer_id"] + "/assessment", headers=alice).raise_for_status()
    client.post(f"{root}/finish", headers=alice).raise_for_status()

    # 1) follow_feedback 실행 중 GET /history/{sid} 비차단 확인
    fb_started, fb_release = Event(), Event()

    def ask_follow(self, prompt, payload, schema):
        assert schema is FollowAdvice
        fb_started.set()
        assert fb_release.wait(5)
        return FollowAdvice(quote="설문을 설계", strength="구체적 역할", improvement="표본 수 추가")

    monkeypatch.setattr(Coach, "ask", ask_follow)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_fut = pool.submit(client.post, f"/history/{sid}/answers/{follow}/feedback", headers=alice)
        try:
            assert fb_started.wait(5)
            assert client.get(f"/history/{sid}", headers=alice).status_code == 200
        finally:
            fb_release.set()
        assert f_fut.result().json()["quote"] == "설문을 설계"

    # 2) evaluate_history 실행 중 GET /history/{sid} 및 중복 POST가 pending 반환, 1회만 모델 호출
    ev_started, ev_release = Event(), Event()
    ev_calls = []

    def ask_eval(self, prompt, payload, schema):
        assert schema is Comparison
        ev_calls.append(payload)
        ev_started.set()
        assert ev_release.wait(5)
        judge = lambda t: dict(status="충족", evidence="분석") if "분석" in t else dict(status="미충족", evidence="부족")
        return Comparison(conditions=[dict(id="C1", X=judge(payload["X"]), Y=judge(payload["Y"]))])

    monkeypatch.setattr(Coach, "ask", ask_eval)
    ev_url = f"/history/{sid}/comparisons/{second['answer_id']}/evaluation"
    with ThreadPoolExecutor(max_workers=2) as pool:
        e_fut = pool.submit(client.post, ev_url, headers=alice)
        try:
            assert ev_started.wait(5)
            snap_during = client.get(f"/history/{sid}", headers=alice).json()
            assert snap_during["retry_comparisons"][0]["evaluation"]["status"] == "pending"
            assert client.post(ev_url, headers=alice).json()["status"] == "pending"
        finally:
            ev_release.set()
        assert e_fut.result().json()["change"] == "개선"
    assert len(ev_calls) == 1 and client.post(ev_url, headers=alice).json()["change"] == "개선"


def test_upload_size_limit_material_validation_and_duplicate_user(accounts, monkeypatch, tmp_path):
    """PR #11 리뷰 권장 7·8·12번: 20MB 업로드 상한(413), material_id 누락 422 / 타 계정 404, 중복 계정 ValueError."""
    client = accounts
    alice, bob = (sign_in(client, name) for name in ("alice", "bob"))

    # 권장 12번: 중복 계정 생성 시 IntegrityError 대신 ValueError
    with pytest.raises(ValueError, match="이미 존재하는 계정명"):
        archive().create_user("alice", "other-password")

    # 권장 8번: 로그인 시 material_id 누락/공백은 422, 타 계정 material_id는 404
    assert client.post("/sessions", data={}, headers=alice).status_code == 422
    assert client.post("/sessions", data={"material_id": ""}, headers=alice).status_code == 422
    bob_mid = client.post("/materials", data=dict(title="B공고", role="백엔드", version="v1"), headers=bob).json()["id"]
    assert client.post("/sessions", data={"material_id": bob_mid}, headers=alice).status_code == 404

    # 권장 7번: PDF / WAV 크기 상한 초과 시 413 반환
    alice_mid = client.post("/materials", data=dict(title="A공고", role="개발", version="v1"), headers=alice).json()["id"]
    sid = client.post("/sessions", data=dict(material_id=alice_mid), headers=alice).json()["session_id"]
    base = client.post(f"/sessions/{sid}/attempts", json={"question_id": "Q01"}, headers=alice).json()
    aid = base["answer_id"]
    client.put(
        f"/sessions/{sid}/attempts/{base['attempt_id']}/answers/{aid}",
        json=dict(question_id="Q01", input_mode="voice", confirmed_text="답변",
                  raw_transcript="답변", duration_seconds=1, clip_id="CL-" + aid),
        headers=alice,
    ).raise_for_status()

    monkeypatch.setattr("api.history.MAX_UPLOAD_BYTES", 64)
    big_pdf = b"%PDF-1.4 " + b"0" * 100
    assert client.post("/materials", data=dict(title="큰파일", role="개발", version="v1"),
                       files={"pdf": ("big.pdf", big_pdf, "application/pdf")}, headers=alice).status_code == 413
    big_wav = b"RIFF\x00\x00\x00\x00WAVE" + b"\x00" * 100
    assert client.put(f"/sessions/{sid}/audio/{aid}", files={"clip": ("big.wav", big_wav)},
                      headers=alice).status_code == 413

    # 비보관 모드 start_session 익명 PDF 상한도 확인
    monkeypatch.delenv("INTERVIEW_DATA_DIR", raising=False)
    assert client.post("/sessions", data={"target_role": "개발"},
                       files={"pdf": ("big.pdf", big_pdf, "application/pdf")}).status_code == 413
