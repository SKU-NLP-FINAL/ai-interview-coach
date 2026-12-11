import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.app import app, sessions
from core.archive import archive, store
from services import portfolio, portfolio_questions
from services.retry_coaching import Advice, Coach, Comparison
from tests.helpers import make_wav
from ui.http_gateway import HttpSessionGateway
from ui.models import ConfirmedAnswer, SessionInput


def _load_sample_pdf() -> bytes:
    return (Path(__file__).resolve().parents[1] / "samples" / "interview.pdf").read_bytes()


def _mock_sample_pdf_models(monkeypatch):
    quotes = [
        "저는 예약 생성과 취소 API를 설계하고 데이터베이스를 관리했습니다.",
        "방 번호와 시간대 조합에 고유 제약을 걸고 중복 요청에는 409를 반환했습니다.",
        "같은 시간대에 요청 20건을 동시에 보내는 실험을 10회 반복했습니다.",
    ]

    def create(**kw):
        return SimpleNamespace(
            output_text=json.dumps(
                {"candidates": [{"quote": q} for q in quotes]},
                ensure_ascii=False,
            )
        )

    def parse(**kw):
        evidence = json.loads(kw["input"][0]["content"][0]["text"])
        rows = [
            portfolio_questions.PortfolioPrompt(
                question=f"포트폴리오 맞춤 질문 {i}번: 동시성 제어와 API 설계 근거는 무엇인가요?",
                page=evidence[i % len(evidence)]["page"],
                quote=evidence[i % len(evidence)]["quote"],
            )
            for i in range(7)
        ]
        return SimpleNamespace(output_parsed=portfolio_questions.PortfolioSet(questions=rows))

    def client(**kwargs):
        return SimpleNamespace(responses=SimpleNamespace(create=create, parse=parse))

    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setattr(portfolio, "OpenAI", client)
    monkeypatch.setattr(portfolio_questions, "OpenAI", client)


def _http_gateway(client: TestClient, token: str | None = None) -> HttpSessionGateway:
    gateway = HttpSessionGateway("http://testserver")
    gateway.token = token

    def request(method, path, **kwargs):
        kwargs.pop("timeout", None)
        if gateway.token:
            headers = dict(kwargs.pop("headers", {}))
            headers["Authorization"] = "Bearer " + gateway.token
            kwargs["headers"] = headers
        response = client.request(method, path, **kwargs)
        response.raise_for_status()
        return response

    gateway.request = request
    return gateway


def test_sample_pdf_extract_and_full_10_question_contract(monkeypatch):
    sample_pdf = _load_sample_pdf()
    extracted = portfolio.extract_pages(sample_pdf)
    assert len(extracted["pages"]) == 1
    page_text = extracted["pages"][0]["text"]
    assert "스터디룸 예약 서비스" in page_text
    assert "409" in page_text

    _mock_sample_pdf_models(monkeypatch)
    client = TestClient(app)
    created = client.post(
        "/sessions",
        data={"target_role": "백엔드 개발자", "job_description": "대용량 트래픽 API 설계"},
        files={"pdf": ("sample.pdf", sample_pdf, "application/pdf")},
    )
    assert created.status_code == 201
    payload = created.json()
    sid = payload["session_id"]
    questions = payload["questions"]
    evidence_by_id = {e["evidence_id"]: e for e in payload["evidence"]}

    assert [q["question_id"] for q in questions] == [f"Q{i:02}" for i in range(1, 11)]
    assert [(q["question_id"], q["topic"]) for q in questions[:3]] == [
        ("Q01", "1분 자기소개"),
        ("Q02", "지원 동기"),
        ("Q03", "강점과 약점"),
    ]
    for q in questions[3:]:
        assert q["topic"] == "포트폴리오"
        assert q["follow_up_of"] is None
        assert len(q["evidence_ids"]) == 1
        ev = evidence_by_id[q["evidence_ids"][0]]
        assert ev["page"] >= 1
        assert " ".join(ev["quote"].split()) in " ".join(extracted["pages"][ev["page"] - 1]["text"].split())

    root = f"/sessions/{sid}"
    # Q01: base confirm -> incomplete -> assess -> pause -> resume same slot -> duplicate confirm/assess -> sufficient finish
    ids1 = client.post(f"{root}/attempts", json={"question_id": "Q01"}).json()
    tid1, aid1 = ids1["attempt_id"], ids1["answer_id"]
    base_body = dict(
        question_id="Q01",
        input_mode="text",
        raw_transcript="저는 백엔드 API를 설계했습니다.",
        confirmed_text="저는 백엔드 API를 설계했습니다.",
        duration_seconds=0,
        clip_id=None,
    )
    assert client.put(f"{root}/attempts/{tid1}/answers/{aid1}", json=base_body).json() == {"saved": True}
    assert client.put(f"{root}/attempts/{tid1}/answers/{aid1}", json=base_body).json() == {"saved": False}
    assert client.put(
        f"{root}/attempts/{tid1}/answers/{aid1}",
        json={**base_body, "confirmed_text": "바뀐 내용"},
    ).status_code == 409
    assert client.get(f"{root}/result").json()["completed_questions"] == 0

    d1 = client.post(f"{root}/attempts/{tid1}/answers/{aid1}/assessment").json()
    assert client.post(f"{root}/attempts/{tid1}/answers/{aid1}/assessment").json() == d1
    fu1_q = d1["next_question"]
    fu1_slot = d1["next_slot"]
    assert fu1_q["follow_up_of"] == "Q01"

    paused = client.patch(
        f"{root}/attempts/{tid1}",
        json={"status": "paused", "parent_answer_id": aid1},
    ).json()
    assert paused["status"] == "paused"
    fu1_body = dict(
        question_id=fu1_q["question_id"],
        input_mode="text",
        raw_transcript="저는 팀 안에서 예약 API와 DB 고유 제약을 직접 설계하고 동시 요청 20건 실험으로 검증했습니다.",
        confirmed_text="저는 팀 안에서 예약 API와 DB 고유 제약을 직접 설계하고 동시 요청 20건 실험으로 검증했습니다.",
        duration_seconds=0,
        clip_id=None,
    )
    assert client.put(f"{root}/attempts/{tid1}/answers/{fu1_slot['answer_id']}", json=fu1_body).status_code == 409

    resumed = client.patch(
        f"{root}/attempts/{tid1}",
        json={"status": "active", "parent_answer_id": aid1},
    ).json()
    assert (resumed["pending"]["attempt_id"], resumed["pending"]["answer_id"]) == (
        fu1_slot["attempt_id"],
        fu1_slot["answer_id"],
    )
    assert resumed["pending"]["question_id"] == fu1_q["question_id"]
    assert client.put(f"{root}/attempts/{tid1}/answers/{fu1_slot['answer_id']}", json=fu1_body).json() == {"saved": True}
    d1_fu = client.post(f"{root}/attempts/{tid1}/answers/{fu1_slot['answer_id']}/assessment").json()
    assert d1_fu["status"] == "completed" and d1_fu["end_reason"] == "sufficient"
    assert client.post(f"{root}/attempts/{tid1}/answers/{fu1_slot['answer_id']}/assessment").json() == d1_fu
    assert client.get(f"{root}/result").json()["completed_questions"] == 1

    # Q02: insufficient first follow-up proceeds to second follow-up and completes on second
    ids2 = client.post(f"{root}/attempts", json={"question_id": "Q02"}).json()
    tid2, aid2 = ids2["attempt_id"], ids2["answer_id"]
    client.put(
        f"{root}/attempts/{tid2}/answers/{aid2}",
        json={**base_body, "question_id": "Q02", "raw_transcript": "지원했습니다.", "confirmed_text": "지원했습니다."},
    ).raise_for_status()
    d2 = client.post(f"{root}/attempts/{tid2}/answers/{aid2}/assessment").json()
    fu2_1_q = d2["next_question"]
    fu2_1_slot = d2["next_slot"]
    client.put(
        f"{root}/attempts/{tid2}/answers/{fu2_1_slot['answer_id']}",
        json={**base_body, "question_id": fu2_1_q["question_id"], "raw_transcript": "노력했습니다.", "confirmed_text": "노력했습니다."},
    ).raise_for_status()
    d2_1 = client.post(f"{root}/attempts/{tid2}/answers/{fu2_1_slot['answer_id']}/assessment").json()
    assert d2_1["status"] == "active" and d2_1["next_question"] is not None
    fu2_2_q = d2_1["next_question"]
    fu2_2_slot = d2_1["next_slot"]
    client.put(
        f"{root}/attempts/{tid2}/answers/{fu2_2_slot['answer_id']}",
        json={**base_body, "question_id": fu2_2_q["question_id"], "raw_transcript": "직접 확인했습니다.", "confirmed_text": "직접 확인했습니다."},
    ).raise_for_status()
    d2_2 = client.post(f"{root}/attempts/{tid2}/answers/{fu2_2_slot['answer_id']}/assessment").json()
    assert d2_2["status"] == "completed" and d2_2["end_reason"] == "followup_limit"
    assert client.get(f"{root}/result").json()["completed_questions"] == 2


def test_pdf_validation_rejects_invalid_inputs(monkeypatch):
    sample_pdf = _load_sample_pdf()
    client = TestClient(app)

    # 1. Invalid PDF bytes
    bad_pdf = client.post(
        "/sessions",
        data={"target_role": "백엔드"},
        files={"pdf": ("bad.pdf", b"not a pdf", "application/pdf")},
    )
    assert bad_pdf.status_code == 422

    # 2. Missing OPENAI_API_KEY
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    no_key = client.post(
        "/sessions",
        data={"target_role": "백엔드"},
        files={"pdf": ("sample.pdf", sample_pdf, "application/pdf")},
    )
    assert no_key.status_code == 422

    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")

    # 3. Empty evidence
    def empty_evidence_client(**kw):
        return SimpleNamespace(
            responses=SimpleNamespace(
                create=lambda **k: SimpleNamespace(output_text=json.dumps({"candidates": []})),
                parse=lambda **k: None,
            )
        )

    monkeypatch.setattr(portfolio, "OpenAI", empty_evidence_client)
    empty_ev = client.post(
        "/sessions",
        data={"target_role": "백엔드"},
        files={"pdf": ("sample.pdf", sample_pdf, "application/pdf")},
    )
    assert empty_ev.status_code == 422

    # Helper with valid 1-page evidence for testing question-set rejections
    quote = "방 번호와 시간대 조합에 고유 제약을 걸고 중복 요청에는 409를 반환했습니다."

    def valid_evidence_client(**kw):
        return SimpleNamespace(
            responses=SimpleNamespace(
                create=lambda **k: SimpleNamespace(output_text=json.dumps({"candidates": [{"quote": quote}]})),
            )
        )

    monkeypatch.setattr(portfolio, "OpenAI", valid_evidence_client)

    bad_sets = [
        # Non-existent page 2
        [portfolio_questions.PortfolioPrompt(question=f"질문 {i}?", page=2, quote=quote) for i in range(7)],
        # Quote outside evidence
        [portfolio_questions.PortfolioPrompt(question=f"질문 {i}?", page=1, quote="근거에 없는 문장") for i in range(7)],
        # Fewer than 7 questions
        [portfolio_questions.PortfolioPrompt(question=f"질문 {i}?", page=1, quote=quote) for i in range(6)],
        # Empty question
        [portfolio_questions.PortfolioPrompt(question="" if i == 0 else f"질문 {i}?", page=1, quote=quote) for i in range(7)],
        # Duplicate question
        [portfolio_questions.PortfolioPrompt(question="중복 질문?", page=1, quote=quote) for _ in range(7)],
        # Empty quote
        [portfolio_questions.PortfolioPrompt(question=f"질문 {i}?", page=1, quote="" if i == 0 else quote) for i in range(7)],
        # Page < 1
        [portfolio_questions.PortfolioPrompt(question=f"질문 {i}?", page=0 if i == 0 else 1, quote=quote) for i in range(7)],
    ]
    for rows in bad_sets:
        monkeypatch.setattr(
            portfolio_questions,
            "OpenAI",
            lambda rows=rows, **kw: SimpleNamespace(
                responses=SimpleNamespace(
                    parse=lambda **k: SimpleNamespace(output_parsed=portfolio_questions.PortfolioSet(questions=rows))
                )
            ),
        )
        res = client.post(
            "/sessions",
            data={"target_role": "백엔드"},
            files={"pdf": ("sample.pdf", sample_pdf, "application/pdf")},
        )
        assert res.status_code == 422


def test_pdf_session_coached_retry_and_results_binding(monkeypatch):
    sample_pdf = _load_sample_pdf()
    _mock_sample_pdf_models(monkeypatch)
    eval_calls = []

    def ask_mock(self, prompt, payload, schema):
        if schema is Advice:
            return Advice(
                quote="예약 API를 설계",
                strength="직접 API를 설계한 경험을 제시했습니다.",
                improvement="동시 요청 검증 수치를 구체적으로 말해보세요.",
                goal_text="구체적인 검증 결과 제시",
                criteria=["동시 요청 실험 결과 언급"],
            )
        assert schema is Comparison
        eval_calls.append(payload)

        def judge(text):
            if "20건" in text:
                return dict(status="충족", evidence="동시 요청 20건")
            return dict(status="미충족", evidence="실험 수치 없음")

        return Comparison(conditions=[dict(id="C1", X=judge(payload["X"]), Y=judge(payload["Y"]))])

    monkeypatch.setattr(Coach, "ask", ask_mock)
    client = TestClient(app)
    gateway = _http_gateway(client)
    sid = gateway.start_session(SessionInput("백엔드 개발자", "API 서버"), sample_pdf)
    questions = gateway.list_questions()

    def complete_q01(base_text: str, fu_text: str, source_answer_id: str | None = None):
        slot = gateway.issue_ids("Q01", source_answer_id)
        base = ConfirmedAnswer("Q01", slot.attempt_id, slot.answer_id, None, 0, base_text, base_text, "text")
        gateway.submit_answer(base)
        fu = gateway.next_follow_up(base.answer_id)
        fu_slot = gateway.issue_ids(fu.question_id)
        fu_ans = ConfirmedAnswer(fu.question_id, fu_slot.attempt_id, fu_slot.answer_id, None, 0, fu_text, fu_text, "text")
        gateway.submit_answer(fu_ans)
        assert gateway.next_follow_up(fu_ans.answer_id) is None
        return base, fu, fu_ans

    a1, fu1_q, fu1_a = complete_q01(
        "저는 예약 API를 설계했습니다.",
        "저는 팀 안에서 방 번호와 시간대 고유 제약을 직접 설계하고 동시 요청 결과를 확인했습니다.",
    )
    assert gateway.get_result().completed_questions == 1

    goal = gateway.prepare_coaching(a1.answer_id)
    assert goal is not None and goal["goal_text"] == "구체적인 검증 결과 제시"
    # Feedback list must never contain duplicate answer_id entries
    feedbacks = gateway.get_feedback()
    assert len(feedbacks) == len({f.answer_id for f in feedbacks})

    a2, fu2_q, fu2_a = complete_q01(
        "저는 예약 API를 설계하고 동시 요청 20건 실험을 확인했습니다.",
        "저는 팀 안에서 각 요청이 409 충돌 응답을 반환하는지 직접 분석하고 결과를 확인했습니다.",
        source_answer_id=a1.answer_id,
    )
    res2 = gateway.get_result()
    assert res2.completed_questions == 1
    assert res2.selected_answer_ids == (a2.answer_id,)
    assert len(res2.retry_comparisons) == 1
    assert res2.retry_comparisons[0]["practice_goal"]["source_answer_id"] == a1.answer_id

    ev1 = gateway.evaluate(a2.answer_id)
    assert ev1["change"] == "개선"
    ev2 = gateway.evaluate(a2.answer_id)
    assert ev2 == ev1 and len(eval_calls) == 1  # cached evaluation

    # 3rd attempt paused: previous completion a2 remains counted
    p3 = gateway.issue_ids("Q01")
    a3_paused = ConfirmedAnswer("Q01", p3.attempt_id, p3.answer_id, None, 0, "중간 보류 답변", "중간 보류 답변", "text")
    gateway.submit_answer(a3_paused)
    fu3_q = gateway.next_follow_up(a3_paused.answer_id)
    gateway.choose_follow_up(a3_paused.answer_id, "skip")
    res_paused = gateway.get_result()
    assert res_paused.completed_questions == 1
    assert res_paused.selected_answer_ids == (a2.answer_id,)

    # Render results via Streamlit AppTest and check card-level binding
    screen = AppTest.from_string("""
import streamlit as st
from ui.results import render_results
g = st.session_state.gateway
render_results(g, g.list_questions(), {}, on_back=lambda: None)
""")
    screen.session_state["gateway"] = gateway
    screen.run(timeout=30)
    assert not screen.exception
    assert screen.metric[0].value == "1 / 10"

    fb_map = {f.answer_id: f for f in gateway.get_feedback()}
    # Check active follow-up card binding (fu2_a)
    fu2_card = screen.get_by_key(f"res_card_{fu2_a.answer_id}")
    fu2_md = [m.value for m in fu2_card.markdown]
    assert any(fu2_q.text in m and "꼬리질문 1" in m for m in fu2_md)
    assert any(fu2_a.confirmed_text in m for m in fu2_md)
    assert any(fb_map[fu2_a.answer_id].strength in m for m in fu2_md)
    assert any(fb_map[fu2_a.answer_id].improvement in m for m in fu2_md)

    # Check previous attempt follow-up card binding (fu1_a) in expander
    fu1_card = screen.expander[0].get_by_key(f"res_card_{fu1_a.answer_id}")
    fu1_md = [m.value for m in fu1_card.markdown]
    assert any(fu1_q.text in m and "꼬리질문 1" in m for m in fu1_md)
    assert any(fu1_a.confirmed_text in m for m in fu1_md)

    # Check 3rd completion picks latest two completed attempts (a2, a4)
    a4, _, _ = complete_q01(
        "세 번째 완료 답변입니다.",
        "저는 팀 안에서 전체 예약 흐름과 예외 처리를 직접 설계하고 결과를 확인했습니다.",
    )
    res_3rd = gateway.get_result()
    assert res_3rd.completed_questions == 1
    assert res_3rd.selected_answer_ids == (a4.answer_id,)
    assert res_3rd.retry_comparisons[0]["previous_answer_id"] == a2.answer_id
    assert res_3rd.retry_comparisons[0]["current_answer_id"] == a4.answer_id
    assert sessions[sid].pdf == sample_pdf


def test_pdf_archive_isolation_restart_and_zero_model_calls_on_read(tmp_path, monkeypatch):
    sample_pdf = _load_sample_pdf()
    _mock_sample_pdf_models(monkeypatch)
    monkeypatch.setenv("INTERVIEW_DATA_DIR", str(tmp_path))
    store.cache_clear()
    archive().create_user("alice", "pw-alice")
    archive().create_user("bob", "pw-bob")

    def ask_mock(self, prompt, payload, schema):
        if schema is Advice:
            return Advice(
                quote="예약 API",
                strength="역할이 분명합니다.",
                improvement="검증 수치를 추가하세요.",
                goal_text="검증 수치 제시",
                criteria=["실험 횟수 또는 건수 제시"],
            )
        assert schema is Comparison
        return Comparison(
            conditions=[
                dict(
                    id="C1",
                    X=dict(status="충족", evidence="20건") if "20건" in payload["X"] else dict(status="미충족", evidence="없음"),
                    Y=dict(status="충족", evidence="20건") if "20건" in payload["Y"] else dict(status="미충족", evidence="없음"),
                )
            ]
        )

    monkeypatch.setattr(Coach, "ask", ask_mock)
    client = TestClient(app)
    alice_token = client.post("/login", json={"username": "alice", "password": "pw-alice"}).json()["token"]
    bob_token = client.post("/login", json={"username": "bob", "password": "pw-bob"}).json()["token"]
    alice_hdr = {"Authorization": "Bearer " + alice_token}
    bob_hdr = {"Authorization": "Bearer " + bob_token}

    mid = client.post(
        "/materials",
        data={"title": "백엔드 공고", "role": "백엔드 개발자", "version": "포트폴리오 v1", "description": "API 개발"},
        files={"pdf": ("sample.pdf", sample_pdf, "application/pdf")},
        headers=alice_hdr,
    ).json()["id"]

    gateway = _http_gateway(client, alice_token)
    gateway.material_id = mid
    sid = gateway.start_session(SessionInput("백엔드 개발자", "API 개발"))
    questions = gateway.list_questions()
    assert [q.question_id for q in questions] == [f"Q{i:02}" for i in range(1, 11)]
    assert all(q.topic == "포트폴리오" and q.evidence_ids for q in questions[3:])

    wav1 = make_wav(1.2)
    wav2 = make_wav(1.5)
    slot1 = gateway.issue_ids("Q01")
    a1 = ConfirmedAnswer("Q01", slot1.attempt_id, slot1.answer_id, f"CL-{slot1.answer_id}", 1, "예약 API를 설계", "예약 API를 설계", "voice")
    gateway.submit_answer(a1)
    gateway.upload_audio(a1.answer_id, wav1)
    fu1_q = gateway.next_follow_up(a1.answer_id)
    fu1_slot = gateway.issue_ids(fu1_q.question_id)
    fu1_a = ConfirmedAnswer(fu1_q.question_id, fu1_slot.attempt_id, fu1_slot.answer_id, None, 0,
                            "저는 팀 안에서 API 오류 처리와 예외 상황을 직접 분석하고 결과를 확인했습니다.",
                            "저는 팀 안에서 API 오류 처리와 예외 상황을 직접 분석하고 결과를 확인했습니다.", "text")
    gateway.submit_answer(fu1_a)
    assert gateway.next_follow_up(fu1_a.answer_id) is None

    slot2 = gateway.issue_ids("Q01", a1.answer_id)
    a2 = ConfirmedAnswer("Q01", slot2.attempt_id, slot2.answer_id, f"CL-{slot2.answer_id}", 2, "예약 API 20건 실험", "예약 API 20건 실험", "voice")
    gateway.submit_answer(a2)
    gateway.upload_audio(a2.answer_id, wav2)
    fu2_q = gateway.next_follow_up(a2.answer_id)
    fu2_slot = gateway.issue_ids(fu2_q.question_id)
    fu2_a = ConfirmedAnswer(fu2_q.question_id, fu2_slot.attempt_id, fu2_slot.answer_id, None, 0,
                            "저는 팀 안에서 고유 제약으로 409 충돌 응답을 직접 설계하고 결과를 확인했습니다.",
                            "저는 팀 안에서 고유 제약으로 409 충돌 응답을 직접 설계하고 결과를 확인했습니다.", "text")
    gateway.submit_answer(fu2_a)
    assert gateway.next_follow_up(fu2_a.answer_id) is None

    assert gateway.evaluate(a2.answer_id)["change"] == "개선"
    assert client.post(f"/sessions/{sid}/finish", headers=alice_hdr).json() == {"id": sid}

    # Simulate server restart and forbid any model call during read/playback
    sessions.clear()
    store.cache_clear()

    def forbid_model(*args, **kwargs):
        raise AssertionError("저장 기록 조회·재생 중에는 모델이 호출되면 안 됩니다.")

    monkeypatch.setattr(portfolio, "OpenAI", forbid_model)
    monkeypatch.setattr(portfolio_questions, "OpenAI", forbid_model)
    monkeypatch.setattr(Coach, "ask", forbid_model)

    # Bob cannot access Alice's material, runs, history, or audio
    assert client.get("/materials", headers=bob_hdr).json() == []
    assert client.get(f"/materials/{mid}/runs", headers=bob_hdr).status_code == 404
    assert client.get(f"/history/{sid}", headers=bob_hdr).status_code == 404
    assert client.get(f"/history/{sid}/audio/{a1.answer_id}", headers=bob_hdr).status_code == 404

    # Alice reads back after restart with zero model calls
    assert len(client.get(f"/materials/{mid}/runs", headers=alice_hdr).json()) == 1
    history = client.get(f"/history/{sid}", headers=alice_hdr).json()
    assert history["completed_questions"] == 1
    assert len(history["evidence"]) == 3
    assert history["retry_comparisons"][0]["evaluation"]["change"] == "개선"
    assert client.get(f"/history/{sid}/audio/{a1.answer_id}", headers=alice_hdr).content == wav1
    assert client.get(f"/history/{sid}/audio/{a2.answer_id}", headers=alice_hdr).content == wav2


    review_screen = AppTest.from_string("""
import streamlit as st
from ui import library
library.review(st.session_state.gateway, st.session_state.history_id)
""")
    review_screen.session_state["gateway"] = gateway
    review_screen.session_state["history_id"] = sid
    review_screen.run(timeout=30)
    assert not review_screen.exception
    assert review_screen.metric[0].value == "1 / 10"
    shown_texts = [t.value for t in review_screen.text]
    assert fu1_q.text in shown_texts and fu2_q.text in shown_texts
    assert len(review_screen.get("audio")) == 2
