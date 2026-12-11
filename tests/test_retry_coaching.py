from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from typing_extensions import get_protocol_members

import pytest
from fastapi.testclient import TestClient

from api.app import app, sessions
from services import retry_coaching
from services.retry_coaching import Advice, COACH_MODEL_TIMEOUT, Coach, Comparison, aggregate
from tests.test_app import _start_interview
from ui.http_gateway import COACHING_HTTP_TIMEOUT, HistoryResultProvider, HttpSessionGateway
from ui.ports import AudioUploader, CoachingProvider, ResultProvider, RetryEvaluator, SessionGateway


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


def test_coach_timeout_has_margin_and_gateway_merges_headers(monkeypatch):
    """PR #11 리뷰 3번·권장 9번: 서버 모델 timeout < 화면 코칭 timeout이고 HttpSessionGateway.request는 헤더를 병합한다."""
    assert COACH_MODEL_TIMEOUT < COACHING_HTTP_TIMEOUT

    captured = {}

    class DummyOpenAI:
        def __init__(self, **kwargs):
            captured["openai_kwargs"] = kwargs
            self.responses = SimpleNamespace(
                parse=lambda **kw: SimpleNamespace(
                    output_parsed=Advice(
                        quote="협력",
                        strength="협업 경험",
                        improvement="역할 설명",
                        goal_text="구체적 역할 제시",
                        criteria=["본인 역할 명시"],
                    )
                )
            )

    monkeypatch.setattr(retry_coaching, "OpenAI", DummyOpenAI)
    Coach("test-key").ask("지시", {"answer": "협력했습니다."}, Advice)
    assert captured["openai_kwargs"]["timeout"] == COACH_MODEL_TIMEOUT

    def fake_request(method, url, timeout, **kwargs):
        captured["http"] = (method, url, timeout, kwargs)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"ok": True})

    monkeypatch.setattr("ui.http_gateway.requests.request", fake_request)
    gw = HttpSessionGateway("http://testserver")
    gw.token = "tok-123"
    gw.request("POST", "/ping", headers={"X-Custom": "1"})
    method, url, timeout, kwargs = captured["http"]
    assert (method, url) == ("POST", "http://testserver/ping")
    assert kwargs["headers"] == {"X-Custom": "1", "Authorization": "Bearer tok-123"}
    assert not hasattr(gw, "history_id")
    for proto in (SessionGateway, CoachingProvider, ResultProvider, RetryEvaluator, AudioUploader):
        for member in get_protocol_members(proto):
            assert callable(getattr(gw, member, None))
    for member in get_protocol_members(RetryEvaluator):
        assert callable(getattr(HistoryResultProvider(gw, "sid-1"), member, None))


def test_prepare_coaching_releases_session_lock_during_model_call(monkeypatch):
    """PR #11 리뷰 3번: prepare_coaching 모델 호출 중에도 같은 세션 /result는 막히지 않고 중복 호출도 1회만 나간다."""
    client = TestClient(app)
    sid = client.post("/sessions", data={"target_role": "백엔드"}).json()["session_id"]
    root = f"/sessions/{sid}"
    ids = client.post(root + "/attempts", json={"question_id": "Q01"}).json()
    attempt = f"{root}/attempts/{ids['attempt_id']}/answers/"
    body = dict(question_id="Q01", input_mode="text", confirmed_text="팀과 협력했습니다.",
                raw_transcript="팀과 협력했습니다.", duration_seconds=0)
    client.put(attempt + ids["answer_id"], json=body).raise_for_status()
    dec = client.post(attempt + ids["answer_id"] + "/assessment").json()
    fu_id = dec["next_slot"]["answer_id"]
    body.update(question_id=dec["next_question"]["question_id"], confirmed_text="역할을 나눴습니다.")
    client.put(attempt + fu_id, json=body).raise_for_status()
    client.post(attempt + fu_id + "/assessment").raise_for_status()

    started, release = Event(), Event()
    advice_calls = []

    def ask(self, prompt, payload, schema):
        assert schema is Advice
        advice_calls.append(payload)
        started.set()
        assert release.wait(5)
        return Advice(quote="협력", strength="협업", improvement="역할 명시",
                      goal_text="본인 역할 설명", criteria=["행동 명시"])

    monkeypatch.setattr(Coach, "ask", ask)
    goal_url = f"{root}/answers/{ids['answer_id']}/practice-goal"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.post, goal_url)
        try:
            assert started.wait(5)
            # 모델 호출 중에도 /result 와 Q02 시도 발급이 락에 막히지 않는다.
            assert client.get(root + "/result").status_code == 200
            assert client.post(root + "/attempts", json={"question_id": "Q02"}).status_code == 201
            second = pool.submit(client.post, goal_url)
        finally:
            release.set()
        assert first.result().json()["goal_text"] == "본인 역할 설명"
        assert second.result().json()["goal_text"] == "본인 역할 설명"
    assert len(advice_calls) == 1
