import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pymupdf
import pytest
import requests
import httpx2
from fastapi.testclient import TestClient
from openai import APITimeoutError
from streamlit.testing.v1 import AppTest

from api.app import app, sessions
from core.archive import archive, store
from services import portfolio, portfolio_questions
from services.b_gateway import BSessionGateway
from services.retry_coaching import Advice, Coach
from tests.helpers import make_wav
from ui.models import ConfirmedAnswer, Question, SessionInput
from ui.sample_gateway import SampleSessionGateway


APP = "../app.py"


def _make_pdf(text: str) -> bytes:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 80), text)
        return doc.tobytes()


def test_b_gateway_prepare_coaching_releases_session_lock_and_deduplicates(monkeypatch, pdf_model):
    """PR #12 리뷰 1번: PDF(B) 게이트웨이 코칭 호출 중에도 /result·타 문항 시도 발급이 막히지 않고 중복 호출은 1회만 나간다."""
    client = TestClient(app)
    sid = client.post(
        "/sessions",
        data={"target_role": "백엔드"},
        files={"pdf": ("sample.pdf", pdf_model, "application/pdf")},
    ).json()["session_id"]
    root = f"/sessions/{sid}"
    ids = client.post(f"{root}/attempts", json={"question_id": "Q01"}).json()
    ap = f"{root}/attempts/{ids['attempt_id']}/answers/"
    body = dict(
        question_id="Q01",
        input_mode="text",
        confirmed_text="팀과 협력해 API를 설계했습니다.",
        raw_transcript="팀과 협력해 API를 설계했습니다.",
        duration_seconds=0,
    )
    client.put(ap + ids["answer_id"], json=body).raise_for_status()
    dec = client.post(ap + ids["answer_id"] + "/assessment").json()
    fu_id = dec["next_slot"]["answer_id"]
    body.update(
        question_id=dec["next_question"]["question_id"],
        confirmed_text="저는 팀 안에서 각 기능의 응답 시간을 직접 분석하고 병목 구간을 찾아 개선했습니다.",
    )
    client.put(ap + fu_id, json=body).raise_for_status()
    client.post(ap + fu_id + "/assessment").raise_for_status()

    started, release = Event(), Event()
    calls = []

    def ask(self, prompt, payload, schema):
        assert schema is Advice
        calls.append(payload)
        started.set()
        assert release.wait(5)
        return Advice(
            quote="협력해 API를 설계",
            strength="협업과 설계 경험 제시",
            improvement="실험 수치를 추가하세요.",
            goal_text="구체적 수치 제시",
            criteria=["실험 수치 언급"],
        )

    monkeypatch.setattr(Coach, "ask", ask)
    goal_url = f"{root}/answers/{ids['answer_id']}/practice-goal"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.post, goal_url)
        try:
            assert started.wait(5)
            assert client.get(f"{root}/result").status_code == 200
            assert client.post(f"{root}/attempts", json={"question_id": "Q02"}).status_code == 201
            second = pool.submit(client.post, goal_url)
        finally:
            release.set()
        assert first.result().json()["goal_text"] == "구체적 수치 제시"
        assert second.result().json()["goal_text"] == "구체적 수치 제시"
    assert len(calls) == 1

    # BSessionGateway.issue_ids 역시 source_answer_id 재시도 시 캐시된 코칭을 재사용하고 슬롯을 안전하게 발급한다.
    retry_slot = client.post(
        f"{root}/attempts",
        json={"question_id": "Q01", "source_answer_id": ids["answer_id"]},
    )
    assert retry_slot.status_code == 201
    assert retry_slot.json()["practice_goal"]["goal_text"] == "구체적 수치 제시"
    assert len(calls) == 1


def test_pdf_timeouts_and_non_archive_request_exception(tmp_path, monkeypatch):
    """PR #12 리뷰 2번: 근거 추출·질문 생성 타임아웃 시 미종료 회차가 남지 않고, 비보관 intake도 traceback 없이 오류를 표시한다."""
    quote = "I designed concurrency control for the backend API server."
    pdf = _make_pdf(quote)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setenv("INTERVIEW_DATA_DIR", str(tmp_path))
    store.cache_clear()
    archive().create_user("alice", "pw")
    client = TestClient(app)
    token = client.post("/login", json={"username": "alice", "password": "pw"}).json()["token"]
    headers = {"Authorization": "Bearer " + token}
    mid = client.post(
        "/materials",
        data={"title": "공고", "role": "백엔드", "version": "v1"},
        files={"pdf": ("sample.pdf", pdf, "application/pdf")},
        headers=headers,
    ).json()["id"]

    captured_client = {}
    captured_create = {}

    def timeout_client(**kwargs):
        captured_client.update(kwargs)

        def create(**ckw):
            captured_create.update(ckw)
            raise APITimeoutError(request=httpx2.Request("POST", "https://api.openai.com/v1/responses"))

        return SimpleNamespace(responses=SimpleNamespace(create=create))

    monkeypatch.setattr(portfolio, "OpenAI", timeout_client)
    before_sessions = set(sessions)
    res = client.post("/sessions", data={"material_id": mid}, headers=headers)
    assert res.status_code == 422
    assert "시간이 초과" in res.json()["detail"]
    assert captured_client["max_retries"] == 0
    assert 0 < captured_client["timeout"] <= 50
    assert 0 < captured_create["timeout"] <= 50
    assert set(sessions) == before_sessions
    with archive().db() as db:
        assert db.execute("SELECT COUNT(*) FROM runs WHERE owner='alice'").fetchone()[0] == 0

    # 남은 deadline이 generate_questions timeout으로 전달되고, 질문 생성 타임아웃도 422 + 고아 행 미생성을 보장한다.
    monkeypatch.setattr(
        portfolio,
        "OpenAI",
        lambda **kw: SimpleNamespace(
            responses=SimpleNamespace(
                create=lambda **ckw: SimpleNamespace(output_text=json.dumps({"candidates": [{"quote": quote}]}))
            )
        ),
    )
    q_client_kwargs = {}

    def timeout_q_client(**kwargs):
        q_client_kwargs.update(kwargs)

        def parse(**pkw):
            raise APITimeoutError(request=httpx2.Request("POST", "https://api.openai.com/v1/responses"))

        return SimpleNamespace(responses=SimpleNamespace(parse=parse))

    monkeypatch.setattr(portfolio_questions, "OpenAI", timeout_q_client)
    res_q = client.post("/sessions", data={"material_id": mid}, headers=headers)
    assert res_q.status_code == 422
    assert "시간이 초과" in res_q.json()["detail"]
    assert q_client_kwargs["max_retries"] == 0
    assert 0 < q_client_kwargs["timeout"] <= 90
    with archive().db() as db:
        assert db.execute("SELECT COUNT(*) FROM runs WHERE owner='alice'").fetchone()[0] == 0

    # 비보관 HTTP 모드 app.py intake에서 ReadTimeout이 나도 Streamlit traceback 없이 오류 문구 표시
    monkeypatch.delenv("INTERVIEW_DATA_DIR", raising=False)
    monkeypatch.setenv("INTERVIEW_API_URL", "http://testserver")

    def fake_http(method, url, timeout, **kwargs):
        if method == "GET" and url.endswith("/features"):
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"history": False})
        if method == "POST" and url.endswith("/sessions"):
            raise requests.ReadTimeout("timed out")
        raise AssertionError(f"unexpected request: {method} {url}")

    monkeypatch.setattr("ui.http_gateway.requests.request", fake_http)
    at = AppTest.from_file(APP, default_timeout=30).run()
    at.text_input(key="intake_role").set_value("백엔드")
    next(b for b in at.button if b.label == "질문 준비").click().run()
    assert not at.exception
    assert at.error and "timed out" in at.error[0].value
    assert at.session_state["stage"] == "intake"


def test_evidence_json_parse_errors_raise_korean_value_error(monkeypatch):
    """PR #12 리뷰 4번: 근거 추출·의미 검증 JSON이 비정상이면 영어 파서 오류나 500 대신 한국어 ValueError/422가 난다."""
    pdf = _make_pdf("I designed concurrency control for the backend API server.")
    pages = portfolio.extract_pages(pdf)["pages"]
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")

    for bad_text in ("{broken json", "[]", json.dumps({"candidates": "not-a-list"})):
        fake_client = SimpleNamespace(
            responses=SimpleNamespace(create=lambda bad=bad_text, **kw: SimpleNamespace(output_text=bad))
        )
        with pytest.raises(ValueError) as exc_info:
            portfolio.extract_evidence(pages, client=fake_client)
        assert "Expecting value" not in str(exc_info.value)
        assert "PDF 근거" in str(exc_info.value)

    # API 엔드포인트에서도 422로 반환되는지 확인
    monkeypatch.setattr(
        portfolio,
        "OpenAI",
        lambda **kw: SimpleNamespace(responses=SimpleNamespace(create=lambda **ckw: SimpleNamespace(output_text="[]"))),
    )
    res = TestClient(app).post(
        "/sessions",
        data={"target_role": "백엔드"},
        files={"pdf": ("sample.pdf", pdf, "application/pdf")},
    )
    assert res.status_code == 422
    assert "PDF 근거" in res.json()["detail"]

    # check_semantic_similarity 경로의 비정상 JSON 응답 방어
    long_page = (
        "저는 대학교 백엔드 개발 동아리에서 스터디룸 예약 API 서버의 동시성 제어 문제를 해결하기 위해 "
        "데이터베이스 고유 제약 조건과 트랜잭션 격리 수준을 직접 설계하고 부하 테스트 도구로 동시 요청 실험을 반복 수행하여 응답 오류율을 크게 낮췄습니다."
    )
    paraphrase = (
        "저는 대학교 백엔드 개발 동아리에서 스터디룸 예약 API 서버의 동시성 제어 문제를 해결하고자 "
        "데이터베이스 고유 제약 조건과 트랜잭션 격리 수준을 직접 설계하고 부하 테스트 도구로 동시 요청 실험을 실행하여 오류율을 줄였습니다."
    )
    responses = iter([
        SimpleNamespace(output_text=json.dumps({"candidates": [{"quote": paraphrase}]}, ensure_ascii=False)),
        SimpleNamespace(output_text="not-json"),
    ])
    sem_client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kw: next(responses)))
    with pytest.raises(ValueError, match="PDF 근거 분석 응답 형식"):
        portfolio.extract_evidence([{"page": 1, "text": long_page}], client=sem_client)


def test_coaching_none_is_not_cached_and_can_be_retried(monkeypatch):
    """PR #12 리뷰 5번: 코칭 검증 실패(None)를 영구 캐시하지 않아 Sample·B·UI에서 다시 시도할 수 있다."""
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    advice_valid = Advice(
        quote="API를 설계",
        strength="직접 API를 설계했습니다.",
        improvement="검증 수치를 덧붙이세요.",
        goal_text="검증 수치 제시",
        criteria=["실험 수치 제시"],
    )
    advice_invalid = Advice(
        quote="답변에 없는 인용",
        strength="강점",
        improvement="개선점",
        goal_text="목표",
        criteria=["기준"],
    )

    # 1. SampleSessionGateway + ui/interview.py AppTest
    responses = iter([advice_invalid, advice_valid])
    monkeypatch.setattr(Coach, "ask", lambda self, prompt, payload, schema: next(responses))

    gw = SampleSessionGateway(api_key="offline-test")
    gw.start_session(SessionInput("백엔드"))
    slot = gw.issue_ids("Q01")
    ans = ConfirmedAnswer("Q01", slot.attempt_id, slot.answer_id, None, 0, "API를 설계했습니다.", "API를 설계했습니다.", "text")
    gw.submit_answer(ans)
    fu1 = gw.next_follow_up(ans.answer_id)
    fu1_slot = gw.issue_ids(fu1.question_id)
    fu1_ans = ConfirmedAnswer(fu1.question_id, fu1_slot.attempt_id, fu1_slot.answer_id, None, 0, "추가 설명", "추가 설명", "text")
    gw.submit_answer(fu1_ans)
    assert gw.next_follow_up(fu1_ans.answer_id) is None

    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["gateway"] = gw
    at.session_state["stage"] = "interview"
    at.session_state["session_input"] = SessionInput("백엔드")
    at.session_state["ans_Q01_v0_ids"] = slot
    at.session_state["ans_Q01_v0_answer"] = ans
    at.session_state[f"fu_{ans.answer_id}"] = fu1
    at.session_state[f"ans_{ans.answer_id}_fu_v0_ids"] = fu1_slot
    at.session_state[f"ans_{ans.answer_id}_fu_v0_answer"] = fu1_ans
    at.session_state[f"fu_{fu1_ans.answer_id}"] = None
    at.run()
    assert not at.exception

    # 1차 클릭: None 반환 → 부족 안내 + '피드백 다시 받기' 버튼 유지
    at.button(key=f"prepare_{ans.answer_id}").click().run()
    assert not at.exception
    assert ans.answer_id not in gw.advice
    assert any("근거가 부족" in c.value for c in at.caption)
    assert at.button(key=f"prepare_{ans.answer_id}").label == "피드백 다시 받기"

    # 2차 클릭: 유효 코칭 반환 → 피드백·'이 피드백으로 다시 연습' 버튼 표시
    at.button(key=f"prepare_{ans.answer_id}").click().run()
    assert not at.exception
    assert ans.answer_id in gw.advice
    assert at.button(key=f"practice_{ans.answer_id}")

    # 2. BSessionGateway 역시 None을 캐시하지 않고 재시도 성공
    b_responses = iter([advice_invalid, advice_valid])
    monkeypatch.setattr(Coach, "ask", lambda self, prompt, payload, schema: next(b_responses))
    b_gw = BSessionGateway(evidence=[{"evidence_id": "E01", "content": "API를 설계했다.", "page": 1}], api_key="offline-test")
    b_gw.start_session(SessionInput("백엔드"))
    b_slot = b_gw.issue_ids("Q01")
    b_ans = ConfirmedAnswer("Q01", b_slot.attempt_id, b_slot.answer_id, None, 0, "API를 설계했습니다.", "API를 설계했습니다.", "text")
    b_gw.submit_answer(b_ans)
    b_fu1 = b_gw.next_follow_up(b_ans.answer_id)
    b_fu1_slot = b_gw.issue_ids(b_fu1.question_id)
    b_fu1_ans = ConfirmedAnswer(
        b_fu1.question_id,
        b_fu1_slot.attempt_id,
        b_fu1_slot.answer_id,
        None,
        0,
        "저는 팀 안에서 API 설계와 성능 분석과 검증을 직접 수행했습니다. 이후 결과를 확인했습니다.",
        "저는 팀 안에서 API 설계와 성능 분석과 검증을 직접 수행했습니다. 이후 결과를 확인했습니다.",
        "text",
    )
    b_gw.submit_answer(b_fu1_ans)
    assert b_gw.next_follow_up(b_fu1_ans.answer_id) is None

    assert b_gw.prepare_coaching(b_ans.answer_id) is None
    assert b_ans.answer_id not in b_gw.advice
    goal = b_gw.prepare_coaching(b_ans.answer_id)
    assert goal is not None and goal["goal_text"] == "검증 수치 제시"
    assert b_ans.answer_id in b_gw.advice


def test_interview_ui_handles_errors_timeouts_and_401(tmp_path, monkeypatch):
    """PR #12 리뷰 3번: 면접 화면에서 꼬리질문 타임아웃/오류, 확정 오류(409/연결), 건너뛰기 409, 토큰 만료(401)에 traceback이 뜨지 않는다."""
    # 1. next_follow_up TimeoutError/HTTPError 후 재시도, confirm 409/ConnectionError, choose_follow_up 409
    gw = SampleSessionGateway()
    gw.start_session(SessionInput("백엔드"))
    q1 = gw.list_questions()[0]
    original_next_fu = gw.next_follow_up
    fu_calls = [0]

    def flaky_next_fu(aid):
        fu_calls[0] += 1
        if fu_calls[0] == 1:
            raise TimeoutError("판단이 진행 중입니다.")
        return original_next_fu(aid)

    gw.next_follow_up = flaky_next_fu

    original_submit = gw.submit_answer
    submit_mode = ["409"]

    def flaky_submit(answer):
        if submit_mode[0] == "409":
            resp = requests.Response()
            resp.status_code = 409
            resp._content = json.dumps({"detail": "이미 확정된 슬롯입니다."}, ensure_ascii=False).encode()
            raise requests.HTTPError(response=resp)
        if submit_mode[0] == "conn":
            raise requests.ConnectionError("네트워크 끊김")
        return original_submit(answer)

    gw.submit_answer = flaky_submit

    at = AppTest.from_file(APP, default_timeout=30)
    at.session_state["gateway"] = gw
    at.session_state["stage"] = "interview"
    at.session_state["session_input"] = SessionInput("백엔드")
    at.run()
    assert not at.exception

    # _on_confirm 409 -> 입력 유지 + 오류 표시
    at.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at.text_area(key="ans_Q01_v0_typed").set_value("유지될 내 답변").run()
    at.button(key="ans_Q01_v0_confirm").click().run()
    assert not at.exception
    assert at.error and "이미 확정된 슬롯입니다." in at.error[0].value
    assert at.text_area(key="ans_Q01_v0_typed").value == "유지될 내 답변"

    # _on_confirm ConnectionError -> 입력 유지 + 오류 표시
    submit_mode[0] = "conn"
    at.button(key="ans_Q01_v0_confirm").click().run()
    assert not at.exception
    assert at.error and "네트워크 끊김" in at.error[0].value
    assert at.text_area(key="ans_Q01_v0_typed").value == "유지될 내 답변"

    # 정상 확정 후 next_follow_up TimeoutError -> fu_ 미캐시 + 재시도 버튼
    submit_mode[0] = "ok"
    at.button(key="ans_Q01_v0_confirm").click().run()
    assert not at.exception
    base_id = gw.list_answers()[0].answer_id
    assert f"fu_{base_id}" not in at.session_state
    assert at.error and "꼬리질문을 불러오지 못했습니다" in at.error[0].value

    # 꼬리질문 다시 불러오기 클릭 -> 정상 로드
    at.button(key=f"retry_fu_{base_id}").click().run()
    assert not at.exception
    assert any("꼬리질문" in s.value for s in at.subheader)

    # choose_follow_up 409 -> traceback 없이 오류 표시
    def fail_choose(aid, choice):
        resp = requests.Response()
        resp.status_code = 409
        resp._content = json.dumps({"detail": "현재 대기 중인 꼬리질문을 확인하세요."}, ensure_ascii=False).encode()
        raise requests.HTTPError(response=resp)

    gw.choose_follow_up = fail_choose
    at.button(key=f"skip_{base_id}").click().run()
    assert not at.exception
    assert at.error and "현재 대기 중인 꼬리질문을 확인하세요." in at.error[0].value

    # 2. 토큰 만료(401) 시 _on_confirm에서 세션 정리 후 로그인 화면 복귀
    monkeypatch.setenv("INTERVIEW_DATA_DIR", str(tmp_path))
    store.cache_clear()
    archive().create_user("alice", "pw")
    api = TestClient(app)
    token = api.post("/login", json={"username": "alice", "password": "pw"}).json()["token"]
    hdr = {"Authorization": "Bearer " + token}
    mid = api.post("/materials", data={"title": "공고", "role": "백엔드", "version": "v1"}, headers=hdr).json()["id"]

    expire_next_put = [False]

    def http_with_401(method, url, timeout, **kwargs):
        if method == "PUT" and "/answers/" in url and expire_next_put[0]:
            resp = requests.Response()
            resp.status_code = 401
            resp._content = json.dumps({"detail": "다시 로그인하세요."}, ensure_ascii=False).encode()
            return resp
        return api.request(method, url, **kwargs)

    monkeypatch.setenv("INTERVIEW_API_URL", "http://testserver")
    monkeypatch.setattr("ui.http_gateway.requests.request", http_with_401)

    at_auth = AppTest.from_file(APP, default_timeout=30).run()
    next(w for w in at_auth.text_input if w.label == "팀 계정").set_value("alice")
    next(w for w in at_auth.text_input if w.label == "비밀번호").set_value("pw")
    next(b for b in at_auth.button if b.label == "로그인").click().run()
    next(b for b in at_auth.button if b.label == "이 자료로 면접 시작").click().run()
    assert at_auth.session_state["stage"] == "interview"

    expire_next_put[0] = True
    at_auth.segmented_control(key="ans_Q01_v0_mode").set_value("text").run()
    at_auth.text_area(key="ans_Q01_v0_typed").set_value("토큰 만료 시 확정").run()
    at_auth.button(key="ans_Q01_v0_confirm").click().run()
    assert not at_auth.exception
    assert next(w for w in at_auth.text_input if w.label == "팀 계정")


def test_pr9_evidence_formats_and_linebreak_quote_compatibility(monkeypatch):
    """PR #9 통합 호환성: exact_match·semantic_verified 출력 형식과 줄바꿈 제거 인용문이 B 질문 생성과 호환된다."""
    raw_page = (
        "사용자 경험을 개선하는 과정에서 큰 즐\n거움을 느꼈으며 백엔드 장애 복구 시간을 단축했습니다. "
        "추가로 저는 대학교 백엔드 동아리에서 예약 API 서버의 동시성 제어 문제를 해결하기 위해 "
        "데이터베이스 고유 제약 조건을 설계하고 부하 테스트를 직접 수행하여 응답 오류율을 낮췄습니다."
    )
    exact_quote = "사용자 경험을 개선하는 과정에서 큰 즐\n거움을 느꼈으며 백엔드 장애 복구 시간을 단축했습니다."
    paraphrase = (
        "저는 대학교 백엔드 동아리에서 예약 API 서버의 동시성 제어 문제를 해결하고자 "
        "데이터베이스 고유 제약 조건을 설계한 뒤 부하 테스트를 실행하여 오류율을 낮췄습니다."
    )
    llm_responses = iter([
        SimpleNamespace(
            output_text=json.dumps(
                {
                    "candidates": [
                        {"quote": exact_quote, "type": ["motivation", "experience"]},
                        {"quote": paraphrase, "type": ["achievement"]},
                    ]
                },
                ensure_ascii=False,
            )
        ),
        SimpleNamespace(
            output_text=json.dumps({"same_meaning": True, "reason": "핵심 경험 일치"}, ensure_ascii=False)
        ),
    ])
    fake_ev_client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kw: next(llm_responses)))
    evidence = portfolio.extract_evidence([{"page": 1, "text": raw_page}], client=fake_ev_client)

    assert len(evidence) == 2
    assert evidence[0]["verification"] == "exact_match"
    assert evidence[0]["quote"] in raw_page
    assert evidence[0]["source_quote"] == evidence[0]["quote"]
    assert evidence[0]["content"] == "사용자 경험을 개선하는 과정에서 큰 즐거움을 느꼈으며 백엔드 장애 복구 시간을 단축했습니다."
    assert evidence[0]["type"] == ["motivation", "experience"]
    assert evidence[0]["category"] == ["motivation", "experience"]

    assert evidence[1]["verification"] == "semantic_verified"
    assert evidence[1]["quote"] in raw_page
    assert evidence[1]["source_quote"] == evidence[1]["quote"]
    assert evidence[1]["content"] == paraphrase
    assert evidence[1]["category"] == ["achievement"]

    # 줄바꿈이 제거된 quote로 질문이 생성되어도 같은 페이지의 verified 근거와 매칭된다.
    pdf = _make_pdf(raw_page)
    monkeypatch.setattr(
        portfolio_questions,
        "OpenAI",
        lambda **kw: SimpleNamespace(
            responses=SimpleNamespace(
                parse=lambda **pkw: SimpleNamespace(
                    output_parsed=portfolio_questions.PortfolioSet(
                        questions=[
                            portfolio_questions.PortfolioPrompt(
                                question=f"맞춤 질문 {i}?",
                                page=1,
                                quote="큰 즐거움을 느꼈으며 백엔드 장애 복구 시간을 단축했습니다." if i == 0 else evidence[1]["quote"],
                            )
                            for i in range(7)
                        ]
                    )
                )
            )
        ),
    )
    custom_questions, _ = portfolio_questions.generate_questions(
        pdf, "백엔드", "서버", "offline-test", verified=evidence
    )
    assert len(custom_questions) == 7
    assert custom_questions[0].evidence_ids == ("E01",)

    b_gw = BSessionGateway(evidence=evidence, api_key="offline-test")
    b_gw.start_session(SessionInput("백엔드"), custom_questions)
    assert [q.question_id for q in b_gw.list_questions()] == [f"Q{i:02}" for i in range(1, 11)]



def test_portfolio_questions_matches_semantic_verified_content_and_quoted_text(monkeypatch):
    """semantic_verified 근거의 content 문장(따옴표 포함)은 매칭되고, 근거 밖 문장·잘못된 페이지는 거부된다."""
    pdf = _make_pdf("Sample PDF text for unit testing.")
    verified = [
        {
            "evidence_id": "E01",
            "page": 3,
            "quote": "던 구조를 바꿨습니다. 연결을 유지하는 기능은 공통 서비스로 옮겼습니다.",
            "source_quote": "던 구조를 바꿨습니다. 연결을 유지하는 기능은 공통 서비스로 옮겼습니다.",
            "content": "프론트엔드 방송 연결 구조를 공통 서비스로 옮겨 화면 이동 후에도 연결이 유지되게 개선했습니다.",
            "verification": "semantic_verified",
        }
    ]

    def set_quotes(page, quote):
        monkeypatch.setattr(
            portfolio_questions,
            "OpenAI",
            lambda **kw: SimpleNamespace(
                responses=SimpleNamespace(
                    parse=lambda **pkw: SimpleNamespace(
                        output_parsed=portfolio_questions.PortfolioSet(
                            questions=[
                                portfolio_questions.PortfolioPrompt(
                                    question=f"맞춤 질문 {i}?",
                                    page=page,
                                    quote=quote if i == 0 else "연결을 유지하는 기능은 공통 서비스로 옮겼습니다.",
                                )
                                for i in range(7)
                            ]
                        )
                    )
                )
            ),
        )

    for ok_quote in (
        "공통 서비스로 옮겨 화면 이동 후에도 연결이 유지되게 개선했습니다.",
        '"공통 서비스로 옮겨 화면 이동 후에도 연결이 유지되게 개선했습니다."',
        "“연결을 유지하는 기능은 공통 서비스로 옮겼습니다.”",
    ):
        set_quotes(3, ok_quote)
        questions, _ = portfolio_questions.generate_questions(
            pdf, "프론트엔드", "React", "offline-test", verified=verified
        )
        assert len(questions) == 7
        assert questions[0].evidence_ids == ("E01",)

    for bad_page, bad_quote in (
        (3, "근거에 전혀 없는 임의 문장입니다."),
        (3, '""'),
        (2, "공통 서비스로 옮겨 화면 이동 후에도 연결이 유지되게 개선했습니다."),
    ):
        set_quotes(bad_page, bad_quote)
        with pytest.raises(ValueError, match="검증된 PDF 근거와 일치하지 않는 질문"):
            portfolio_questions.generate_questions(
                pdf, "프론트엔드", "React", "offline-test", verified=verified
            )


def test_delete_material_api_and_library_ui(tmp_path, monkeypatch):
    """연습 자료 삭제 API 및 UI: 비로그인 401, 타 계정 404, 소유자 삭제 시 DB·파일·메모리 정리 및 기록 존재 시 확인 절차를 거친다."""
    monkeypatch.setenv("INTERVIEW_DATA_DIR", str(tmp_path))
    store.cache_clear()
    archive().create_user("alice", "pw")
    archive().create_user("bob", "pw")
    client = TestClient(app)
    alice_tok = client.post("/login", json={"username": "alice", "password": "pw"}).json()["token"]
    bob_tok = client.post("/login", json={"username": "bob", "password": "pw"}).json()["token"]
    alice_hdr = {"Authorization": "Bearer " + alice_tok}
    bob_hdr = {"Authorization": "Bearer " + bob_tok}

    pdf = _make_pdf("Sample PDF resume.")
    mid = client.post(
        "/materials",
        data={"title": "공고1", "role": "보안관제", "version": "v1"},
        files={"pdf": ("resume.pdf", pdf, "application/pdf")},
        headers=alice_hdr,
    ).json()["id"]

    with archive().db() as db:
        pdf_name = db.execute("SELECT pdf FROM materials WHERE id=?", (mid,)).fetchone()[0]
    assert (archive().files / pdf_name).exists()

    # 진행 중인 회차와 종료 회차(WAV 포함) 생성
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setattr(
        portfolio,
        "OpenAI",
        lambda **kw: SimpleNamespace(
            responses=SimpleNamespace(
                create=lambda **ckw: SimpleNamespace(output_text=json.dumps({"candidates": [{"quote": "Sample PDF resume."}]}))
            )
        ),
    )
    monkeypatch.setattr(
        portfolio_questions,
        "OpenAI",
        lambda **kw: SimpleNamespace(
            responses=SimpleNamespace(
                parse=lambda **pkw: SimpleNamespace(
                    output_parsed=portfolio_questions.PortfolioSet(
                        questions=[
                            portfolio_questions.PortfolioPrompt(
                                question=f"질문 {i}?", page=1, quote="Sample PDF resume."
                            )
                            for i in range(7)
                        ]
                    )
                )
            )
        ),
    )

    finished_sid = client.post("/sessions", data={"material_id": mid}, headers=alice_hdr).json()["session_id"]
    slot = client.post(f"/sessions/{finished_sid}/attempts", json={"question_id": "Q01"}, headers=alice_hdr).json()
    aid = slot["answer_id"]
    client.put(
        f"/sessions/{finished_sid}/attempts/{slot['attempt_id']}/answers/{aid}",
        json=dict(
            question_id="Q01",
            input_mode="voice",
            confirmed_text="음성 답변",
            raw_transcript="음성 답변",
            duration_seconds=1,
            clip_id="CL-" + aid,
        ),
        headers=alice_hdr,
    ).raise_for_status()
    client.put(
        f"/sessions/{finished_sid}/audio/{aid}",
        files={"clip": ("a.wav", make_wav(1))},
        headers=alice_hdr,
    ).raise_for_status()
    client.post(f"/sessions/{finished_sid}/finish", headers=alice_hdr).raise_for_status()

    active_sid = client.post("/sessions", data={"material_id": mid}, headers=alice_hdr).json()["session_id"]
    assert active_sid in sessions

    with archive().db() as db:
        wav_name = db.execute("SELECT file FROM recordings WHERE run=?", (finished_sid,)).fetchone()[0]
    assert (archive().files / wav_name).exists()

    # 비로그인 401, 타 계정 404 및 데이터 보존
    assert client.delete(f"/materials/{mid}").status_code == 401
    assert client.delete(f"/materials/{mid}", headers=bob_hdr).status_code == 404
    assert (archive().files / pdf_name).exists()
    assert (archive().files / wav_name).exists()

    # 소유자 삭제 시 DB·디스크·메모리 회차 모두 삭제
    deleted = client.delete(f"/materials/{mid}", headers=alice_hdr)
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "deleted_runs": 2}
    assert active_sid not in sessions
    assert not (archive().files / pdf_name).exists()
    assert not (archive().files / wav_name).exists()
    with archive().db() as db:
        assert db.execute("SELECT COUNT(*) FROM materials WHERE id=?", (mid,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM runs WHERE material=?", (mid,)).fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM recordings WHERE run=?", (finished_sid,)).fetchone()[0] == 0

    # UI 흐름: 기록 없는 자료 1클릭 삭제 + 종료 기록 있는 자료 확인 후 삭제
    mid_empty = client.post(
        "/materials",
        data={"title": "기록없는자료", "role": "개발", "version": "v1"},
        headers=alice_hdr,
    ).json()["id"]
    mid_with_run = client.post(
        "/materials",
        data={"title": "기록있는자료", "role": "개발", "version": "v2"},
        headers=alice_hdr,
    ).json()["id"]
    run_sid = client.post("/sessions", data={"material_id": mid_with_run}, headers=alice_hdr).json()["session_id"]
    client.post(f"/sessions/{run_sid}/finish", headers=alice_hdr).raise_for_status()

    monkeypatch.setenv("INTERVIEW_API_URL", "http://testserver")
    monkeypatch.setattr(
        "ui.http_gateway.requests.request",
        lambda method, url, timeout, **kwargs: client.request(method, url, **kwargs),
    )
    at = AppTest.from_file(APP, default_timeout=30).run()
    next(w for w in at.text_input if w.label == "팀 계정").set_value("alice")
    next(w for w in at.text_input if w.label == "비밀번호").set_value("pw")
    next(b for b in at.button if b.label == "로그인").click().run()

    # 최신 등록된 자료는 mid_with_run → selectbox를 mid_empty로 변경해 즉시 삭제
    at.selectbox[0].set_value(mid_empty).run()
    at.button(key="delete_material").click().run()
    assert not at.exception
    assert any("연습 자료를 삭제했습니다." in s.value for s in at.success)
    assert [m["id"] for m in client.get("/materials", headers=alice_hdr).json()] == [mid_with_run]

    # 종료 기록 있는 자료는 취소 후 유지, 삭제 확인 클릭 시 삭제
    at.button(key="delete_material").click().run()
    assert any("종료한 연습 기록 1건" in w.value for w in at.warning)
    at.button(key="cancel_delete_material").click().run()
    assert len(client.get("/materials", headers=alice_hdr).json()) == 1

    at.button(key="delete_material").click().run()
    at.button(key="confirm_delete_material").click().run()
    assert not at.exception
    assert client.get("/materials", headers=alice_hdr).json() == []
    assert any("첫 연습에 사용할 공고" in i.value for i in at.info)
