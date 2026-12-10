"""Account library and review of saved interview attempts."""
from datetime import datetime
from zoneinfo import ZoneInfo

import streamlit as st

from ui.models import ConfirmedAnswer, Feedback, SessionInput
from ui.results import _render_answer_card, _render_comparisons


def login(gateway):
    st.title("면접 연습 로그인")
    with st.form("login", clear_on_submit=True):
        username = st.text_input("팀 계정")
        password = st.text_input("비밀번호", type="password")
        if st.form_submit_button("로그인"):
            gateway.token = gateway.request("POST", "/login", json=dict(username=username, password=password)).json()["token"]
            st.rerun()


def library(gateway):
    st.title("내 연습 자료")
    with st.expander("공고·자기소개서 버전 추가"):
        with st.form("material", clear_on_submit=False):
            title = st.text_input("공고명")
            role = st.text_input("지원 직무")
            description = st.text_area("공고 본문")
            version = st.text_input("자기소개서 버전", value="자기소개서 없음")
            pdf = st.file_uploader("자기소개서 PDF", type="pdf")
            if st.form_submit_button("자료 저장"):
                files = {"pdf": (pdf.name, pdf.getvalue(), "application/pdf")} if pdf else None
                created = gateway.request("POST", "/materials", data=dict(title=title, role=role,
                                          description=description, version=version), files=files).json()
                st.session_state["material_choice"] = created["id"]
                st.rerun()
    rows = gateway.request("GET", "/materials").json()
    if not rows:
        st.info("첫 연습에 사용할 공고와 자기소개서 버전을 추가하세요.")
        return
    options = {m["id"]: m for m in rows}
    mid = st.selectbox("연습 자료", list(options), key="material_choice",
                       format_func=lambda k: f"{options[k]['title']} · {options[k]['role']} · {options[k]['version']}")
    material = options[mid]
    st.text(material["description"])
    if st.button("이 자료로 면접 시작"):
        gateway.material_id = mid
        settings = SessionInput(material["role"], material["description"])
        st.session_state["session_id"] = gateway.start_session(settings)
        st.session_state["session_input"] = settings
        st.session_state["stage"] = "interview"
        st.rerun()
    records = gateway.request("GET", f"/materials/{mid}/runs").json()
    st.subheader("종료한 연습")
    for row in records:
        date = datetime.fromtimestamp(row["finished"], ZoneInfo("Asia/Seoul"))
        if st.button(f"{date:%Y-%m-%d %H:%M:%S} · {row['completed_questions']}/10 완료", key=row["id"]):
            open_record(gateway, row["id"])
            st.rerun()


def open_record(gateway, sid):
    gateway.history_id = sid
    st.session_state["stage"] = "history"


def review(gateway):
    path = "/history/" + gateway.history_id
    item = gateway.request("GET", path).json()
    st.title("면접 기록")
    st.metric("완료한 기본 문항", f"{item['completed_questions']} / 10")
    questions = {q["question_id"]: q for q in item["questions"]}
    answers = [ConfirmedAnswer(**a) for a in item["answers"]]
    feedback = {f["answer_id"]: Feedback(**f) for f in item["feedback"]}
    counts = {}
    for attempt in item["attempts"]:
        group = [a for a in answers if a.attempt_id == attempt["attempt_id"]]
        if not group:
            continue
        qid = group[0].question_id
        counts[qid] = counts.get(qid, 0) + 1
        st.subheader(f"{qid} · {counts[qid]}번째 시도")
        for i, answer in enumerate(group):
            label = f"꼬리질문 {i}" if i else "기본 질문"
            st.text(questions[answer.question_id]["text"])
            clips = {}
            if answer.input_mode == "voice":
                clips[answer.clip_id] = gateway.request("GET", f"{path}/audio/{answer.answer_id}").content
            _render_answer_card(answer, label, status=None, feedback=feedback.get(answer.answer_id),
                                clip_store=clips, missing_feedback="피드백 미생성")
            if i and answer.answer_id not in feedback and st.button("이 꼬리답변 피드백 받기", key="feedback_" + answer.answer_id):
                gateway.request("POST", f"{path}/answers/{answer.answer_id}/feedback", timeout=65)
                st.rerun()
    _render_comparisons(gateway, item["retry_comparisons"], answers)
