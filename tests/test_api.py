from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

from services import portfolio_questions as portfolio

from fastapi.testclient import TestClient

from api.app import app, sessions


def test_session_http_contract(monkeypatch):
    client = TestClient(app)
    attachment = b"%PDF-1.4 test"
    def parse(**kwargs):
        assert kwargs["input"][0]["content"][0]["file_data"].startswith("data:application/pdf;base64,")
        questions = [portfolio.PortfolioPrompt(question=f"프로젝트 경험 {i}?", page=1, quote="서비스 시연")
                     for i in range(7)]
        return SimpleNamespace(output_parsed=portfolio.PortfolioSet(questions=questions))

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setattr(portfolio, "OpenAI", lambda **kw: SimpleNamespace(responses=SimpleNamespace(parse=parse)))
    created = client.post("/sessions", data={"target_role": "기술영업"},
                          files={"pdf": ("sample.pdf", attachment, "application/pdf")})
    assert created.status_code == 201
    sid = created.json()["session_id"]
    assert sessions[sid].pdf == attachment
    root = f"/sessions/{sid}"
    questions = created.json()["questions"]
    assert len(questions) == 10 and questions[-1]["text"] == "프로젝트 경험 6?"
    assert questions[-1]["evidence_ids"] == [created.json()["evidence"][-1]["evidence_id"]]
    assert client.post(root + "/attempts", json={"question_id": "Q10"}).status_code == 201
    assert client.post(root + "/attempts", json={"question_id": "Q11"}).status_code == 422
    ids = client.post(root + "/attempts", json={"question_id": "Q01"}).json()
    attempt = root + "/attempts/" + ids["attempt_id"]
    answer = attempt + "/answers/" + ids["answer_id"]
    body = dict(question_id="Q01", input_mode="text", confirmed_text="지원했습니다.",
                raw_transcript="지원했습니다.", duration_seconds=0)
    assert client.post(answer + "/assessment").status_code == 409
    assert client.put(answer, json=body).json() == {"saved": True}
    assert client.put(answer, json=body).json() == {"saved": False}
    assert client.put(answer, json={**body, "confirmed_text": "다른 답변"}).status_code == 409
    assert client.put(answer.replace(ids["attempt_id"], "wrong"), json=body).status_code == 404
    assert client.get(root + "/result").json()["completed_questions"] == 0

    started, release = Event(), Event()
    gateway = sessions[sid].gateway
    original = gateway.next_follow_up

    def delayed(aid):
        started.set()
        assert release.wait(5)
        return original(aid)

    monkeypatch.setattr(gateway, "next_follow_up", delayed)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(client.post, answer + "/assessment")
        try:
            assert started.wait(5)
            assert client.post(answer + "/assessment").status_code == 202
        finally:
            release.set()
        decision = first.result().json()
    assert client.post(answer + "/assessment").json() == decision
    for status in ("paused", "active"):
        state = client.patch(attempt, json={"parent_answer_id": ids["answer_id"], "status": status}).json()
        assert state["pending"]["answer_id"] == decision["next_slot"]["answer_id"]


def test_compare_two_completed_voice_attempts_over_http():
    client = TestClient(app)
    sid = client.post("/sessions", data={"target_role": "영업"}).json()["session_id"]
    root = f"/sessions/{sid}"
    completed = []
    for raw, seconds in [("저는 일단 " * 3, 68), ("먼저 듣겠습니다", 54)]:
        ids = client.post(root + "/attempts", json={"question_id": "Q01"}).json()
        completed.append(ids["answer_id"])
        path = root + "/attempts/" + ids["attempt_id"] + "/answers/"
        body = dict(question_id="Q01", input_mode="voice", confirmed_text="수정한 답변",
                    raw_transcript=raw, duration_seconds=seconds, clip_id="clip")
        answer = path + ids["answer_id"]
        assert client.put(answer, json=body).json()["saved"]
        assert client.get(root + "/result").json()["retry_comparisons"] == []
        decision = client.post(answer + "/assessment").json()
        follow = path + decision["next_slot"]["answer_id"]
        body.update(question_id=decision["next_question"]["question_id"], raw_transcript="저는 일단 " * 4)
        assert client.put(follow, json=body).json()["saved"]
        assert client.post(follow + "/assessment").json()["status"] == "completed"
    result = client.get(root + "/result").json()
    assert result["completed_questions"] == 1
    assert result["retry_comparisons"] == [
        dict(question_id="Q01", previous_answer_id=completed[0], current_answer_id=completed[1],
             voice_metrics=dict(previous_seconds=68, current_seconds=54,
                                phrases=[dict(phrase="저는 일단", previous_count=3, current_count=0)]))]
