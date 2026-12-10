import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.app import app, sessions
from api.history import FollowAdvice
from core.archive import archive, store
from services.retry_coaching import Advice, Coach, Comparison
from tests.helpers import make_wav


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
