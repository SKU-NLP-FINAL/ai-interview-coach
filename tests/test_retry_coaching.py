from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

from api.app import app, sessions
from services.retry_coaching import Advice, Coach, Comparison, aggregate
from tests.test_app import _start_interview


def verdict(status):
    return {"status": status, "evidence": "근거" if status == "충족" else "행동 설명 부족"}


@pytest.mark.parametrize("old,new,change,common", [
    (["미충족"], ["충족"], "개선", 1),
    (["충족"], ["미충족"], "충족 항목 감소", 1),
    (["충족"], ["충족"], "유지", 1),
    (["충족", "미충족"], ["미충족", "충족"], "항목별 변화", 2),
    (["미충족"], ["판단 보류"], "판단 보류", 0),
])
def test_blind_order(old, new, change, common):
    criteria = [dict(id=str(i), text="행동 설명") for i in range(len(old))]
    for reverse in (False, True):
        x, y = (new, old) if reverse else (old, new)
        output = Comparison(conditions=[dict(id=c["id"], X=verdict(a), Y=verdict(b))
                                        for c, a, b in zip(criteria, x, y)])
        result = aggregate(dict(criteria=criteria), output, "이전 근거", "최근 근거", reverse)
        assert (result["change"], result["common"]) == (change, common)
        assert [c["current"]["status"] for c in result["conditions"]] == new


def test_unknown_quotes_and_duplicate_ids():
    goal = dict(criteria=[dict(id="C1", text="행동")])
    row = dict(id="C1", X=verdict("충족"), Y=verdict("충족"))
    for rows in ([row, row], [], [row]):
        with pytest.raises(ValueError):
            aggregate(goal, Comparison(conditions=rows), "없는 인용", "없는 인용", False)


def test_streamlit_fastapi_coached_retry(monkeypatch):
    client = TestClient(app)
    monkeypatch.setenv("INTERVIEW_API_URL", "http://testserver")
    def request(method, url, timeout, **kwargs):
        return client.request(method, url, **kwargs)
    monkeypatch.setattr("ui.http_gateway.requests.request", request)
    started, release = Event(), Event()
    calls = []
    def ask(self, prompt, payload, schema):
        if schema is Advice:
            return Advice(quote="협력", strength="팀 경험", improvement="행동을 설명하세요.",
                          goal_text="내 역할 설명", criteria=["본인 행동 제시"])
        calls.append(payload)
        if len(calls) == 1:
            raise ValueError("잘못된 근거")
        started.set()
        assert release.wait(5)
        def judge(text):
            return dict(status="충족", evidence="배정") if "배정" in text else verdict("미충족")
        return Comparison(conditions=[dict(id="C1", X=judge(payload["X"]), Y=judge(payload["Y"]))])
    monkeypatch.setattr(Coach, "ask", ask)
    at = _start_interview()
    gateway = at.session_state["gateway"]
    def submit(prefix, text):
        at.segmented_control(key=prefix + "_mode").set_value("text").run()
        at.text_area(key=prefix + "_typed").set_value(text).run()
        at.button(key=prefix + "_confirm").click().run()
        assert not at.exception
    def complete_follow(base):
        submit(f"ans_{base}_fu_v0", "다시 확인했습니다.")
    submit("ans_Q01_v0", "팀과 협력했습니다.")
    first = gateway.list_answers()[0].answer_id
    complete_follow(first)
    at.button(key="prepare_" + first).click().run()
    at.button(key="practice_" + first).click().run()
    assert any("내 역할 설명" in m.value for m in at.info)
    submit("ans_Q01_v1", "제가 역할을 배정했습니다.")
    current = gateway.list_answers()[-1].answer_id
    path = gateway.path + f"/retry-comparisons/{current}/evaluation"
    assert client.post(path).status_code == 409 and not calls
    complete_follow(current)
    at.button(key="iv_finish").click().run()
    at.button(key="evaluate_" + current).click().run()
    assert at.warning and at.metric[0].value == "1 / 10"
    with ThreadPoolExecutor() as pool:
        future = pool.submit(client.post, path)
        try:
            assert started.wait(5)
            assert client.post(path).json()["status"] == "pending"
        finally:
            release.set()
        assert future.result().json()["change"] == "개선"
    at.run()
    assert not at.exception and any("다음 연습" in m.value for m in at.info)
    assert client.post(path).json()["current_count"] == 1 and len(calls) == 2
    assert gateway.get_result().retry_comparisons[0]["voice_metrics"] is None
    assert len(sessions[gateway.path.split("/")[-1]].gateway.session.records()["attempts"]) == 2

    # Third completion points back to the first. The actual previous answer is the second.
    ids = client.post(gateway.path + "/attempts", json=dict(question_id="Q01", source_answer_id=first)).json()
    third = ids["answer_id"]
    answers = f"{gateway.path}/attempts/{ids['attempt_id']}/answers/"
    body = dict(question_id="Q01", input_mode="text", raw_transcript="세 번째", confirmed_text="세 번째",
                duration_seconds=0)
    assert client.put(answers + third, json=body).status_code == 200
    decision = client.post(answers + third + "/assessment").json()
    follow = answers + decision["next_slot"]["answer_id"]
    body["question_id"] = decision["next_question"]["question_id"]
    assert client.put(follow, json=body).status_code == 200
    assert client.post(follow + "/assessment").json()["status"] == "completed"
    pair, = gateway.get_result().retry_comparisons
    assert pair["previous_answer_id"] == current and pair["current_answer_id"] == third
    assert "practice_goal" not in pair and "evaluation" not in pair
    assert client.post(gateway.path + f"/retry-comparisons/{third}/evaluation").status_code == 409
    assert len(calls) == 2
