import json
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.app import app
from services import portfolio, portfolio_questions
from ui.http_gateway import HttpSessionGateway
from ui.models import ConfirmedAnswer, SessionInput


def test_pdf_to_results_screen(pdf_model):
    api = TestClient(app)
    gateway = HttpSessionGateway("http://testserver")

    def request(method, path, **kwargs):
        kwargs.pop("timeout", None)
        response = api.request(method, path, **kwargs)
        response.raise_for_status()
        return response

    gateway.request = request
    gateway.start_session(SessionInput("개발", None), pdf_model)
    questions = gateway.list_questions()
    assert [q.question_id for q in questions] == [f"Q{i:02}" for i in range(1, 11)]
    assert all(q.evidence_ids == ["E01"] for q in questions[3:])
    prompts = []
    for i, base in enumerate(questions):
        question = base
        count = 0
        while question:
            ids = gateway.issue_ids(question.question_id)
            answer = "조사했습니다."
            if i and count:
                answer = "저는 팀 안에서 각 기능의 응답 시간을 직접 분석하고 병목 구간을 찾아 개선했습니다."
            gateway.submit_answer(ConfirmedAnswer(question.question_id, ids.attempt_id, ids.answer_id,
                                                   None, 0, answer, answer, "text"))
            question = gateway.next_follow_up(ids.answer_id)
            count += 1
            if question:
                prompts.append(question.text)
            assert count <= 3
        assert count == (3 if i == 0 else 2)

    assert gateway.get_result().completed_questions == 10
    assert len(gateway.get_feedback()) == 21
    screen = AppTest.from_string("""
import streamlit as st
from ui.results import render_results
g = st.session_state.gateway
render_results(g, g.list_questions(), {}, on_back=lambda: None)
""")
    screen.session_state["gateway"] = gateway
    screen.run(timeout=30)
    assert not screen.exception
    assert screen.metric[0].value == "10 / 10"
    cards = [m.value for m in screen.markdown]
    assert sum("**잘한 점**" in m for m in cards) == 21
    assert sum("**보완할 점**" in m for m in cards) == 21
    assert sum("꼬리질문" in m and any(p in m for p in prompts) for m in cards) == 11
