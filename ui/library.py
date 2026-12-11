"""Account library and review of saved interview attempts.

출처: README.md "팀 계정으로 연습 기록 보관하기", PR #11 리뷰 반영.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import streamlit as st
import requests

from ui.http_gateway import COACHING_HTTP_TIMEOUT, HistoryResultProvider
from ui.models import ConfirmedAnswer, Feedback, SessionInput
from ui.results import render_answer_card, render_comparisons


def login(gateway):
    """팀 계정 로그인 폼을 그리고 발급받은 토큰을 게이트웨이에 저장한다.

    입력: gateway(request 메서드를 가진 HttpSessionGateway)
    출력: 없음(로그인 성공 시 토큰 저장 후 재실행).
    출처: README.md "팀 계정으로 연습 기록 보관하기".
    """
    st.title("면접 연습 로그인")
    with st.form("login", clear_on_submit=True):
        username = st.text_input("팀 계정")
        password = st.text_input("비밀번호", type="password")
        if st.form_submit_button("로그인"):
            gateway.token = gateway.request("POST", "/login", json=dict(username=username, password=password)).json()["token"]
            st.rerun()


def library(gateway):
    """계정의 공고·자기소개서 자료 등록·선택과 종료 회차 목록 화면을 그린다.

    입력: gateway(HttpSessionGateway)
    출력: 없음(자료 생성, 면접 시작 또는 종료 회차 복습 화면으로 전환).
    출처: README.md "팀 계정으로 연습 기록 보관하기".
    """
    st.title("내 연습 자료")
    if notice := st.session_state.pop("library_notice", None):
        st.success(notice)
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
                st.session_state["library_notice"] = "연습 자료를 저장했습니다."
                st.rerun()
    rows = gateway.request("GET", "/materials").json()
    if not rows:
        st.info("첫 연습에 사용할 공고와 자기소개서 버전을 추가하세요.")
        return
    options = {m["id"]: m for m in rows}
    if st.session_state.get("material_choice") not in options:
        st.session_state.pop("material_choice", None)
    mid = st.selectbox(
        "연습 자료",
        list(options),
        key="material_choice",
        format_func=lambda k: (
            f"{options[k]['title']} · {options[k]['role']} · {options[k]['version']}"
            + (" · PDF" if options[k].get("has_pdf") else "")
        ),
    )
    material = options[mid]
    st.text(material["description"])
    records = gateway.request("GET", f"/materials/{mid}/runs").json()
    with st.container(horizontal=True):
        start_clicked = st.button("이 자료로 면접 시작", type="primary")
        delete_clicked = st.button("선택한 자료 삭제", key="delete_material")
    if start_clicked:
        gateway.material_id = mid
        settings = SessionInput(material["role"], material["description"])
        with st.spinner("면접 질문을 준비하고 있습니다. PDF가 있으면 최대 1분 정도 걸릴 수 있습니다."):
            st.session_state["session_id"] = gateway.start_session(settings)
        st.session_state["session_input"] = settings
        st.session_state["stage"] = "interview"
        st.rerun()
    if delete_clicked:
        if records:
            st.session_state["confirm_delete_mid"] = mid
        else:
            gateway.request("DELETE", f"/materials/{mid}")
            st.session_state.pop("material_choice", None)
            st.session_state.pop("confirm_delete_mid", None)
            st.session_state["library_notice"] = "연습 자료를 삭제했습니다."
            st.rerun()
    if st.session_state.get("confirm_delete_mid") == mid:
        st.warning(f"이 자료의 종료한 연습 기록 {len(records)}건과 녹음도 함께 삭제됩니다.")
        with st.container(horizontal=True):
            if st.button("삭제 확인", key="confirm_delete_material", type="primary"):
                gateway.request("DELETE", f"/materials/{mid}")
                st.session_state.pop("material_choice", None)
                st.session_state.pop("confirm_delete_mid", None)
                st.session_state["library_notice"] = "연습 자료를 삭제했습니다."
                st.rerun()
            if st.button("취소", key="cancel_delete_material"):
                st.session_state.pop("confirm_delete_mid", None)
                st.rerun()
    st.subheader("종료한 연습")
    for row in records:
        date = datetime.fromtimestamp(row["finished"], ZoneInfo("Asia/Seoul"))
        total = row.get("total_questions") or 10
        if st.button(f"{date:%Y-%m-%d %H:%M:%S} · {row['completed_questions']}/{total} 완료", key=row["id"]):
            open_record(row["id"])
            st.rerun()


def open_record(sid):
    """종료 회차 복습 화면으로 전환한다.

    입력: sid(조회할 종료 회차 ID) / 출력: 없음(st.session_state["history_id"], "stage" 갱신).
    출처: PR #11 리뷰 2번(상태를 게이트웨이가 아닌 세션 상태에 분리).
    """
    st.session_state["history_id"] = sid
    st.session_state["stage"] = "history"


def review(gateway, history_id):
    """종료된 연습 회차의 질문·확정 답변·녹음(세션 캐시)·피드백·재연습 비교를 표시한다.

    입력: gateway(HttpSessionGateway), history_id(종료 회차 ID)
    출력: 없음(온디맨드 꼬리답변 피드백·재연습 평가 요청 가능).
    출처: README.md "팀 계정으로 연습 기록 보관하기", ui/results.py render_answer_card·render_comparisons.
    """
    path = "/history/" + history_id
    item = gateway.request("GET", path).json()
    st.title("면접 기록")
    with st.expander("기록 다운로드"):
        kind = st.radio("파일 형식", ["PDF", "MP4"], horizontal=True)
        st.caption("PDF에는 답변과 피드백이, MP4에는 같은 기록과 저장한 답변 음성이 들어갑니다.")
        if st.button("파일 준비", key=f"export_{history_id}"):
            try:
                with st.spinner("기록을 파일로 만드는 중입니다."):
                    response = gateway.request("GET", f"{path}/export/{kind.lower()}", timeout=600)
                st.download_button(f"{kind} 다운로드", response.content,
                                   file_name=f"interview-{history_id}.{kind.lower()}",
                                   mime="application/pdf" if kind == "PDF" else "video/mp4",
                                   on_click="ignore")
            except requests.RequestException:
                st.error("파일을 준비하지 못했습니다. 다시 시도해 주세요.")
    total = item.get("total_questions") or 10
    st.metric("완료한 기본 문항", f"{item['completed_questions']} / {total}")
    questions = {q["question_id"]: q for q in item["questions"]}
    answers = [ConfirmedAnswer(**a) for a in item["answers"]]
    feedback = {f["answer_id"]: Feedback(**f) for f in item["feedback"]}
    # 계정·로그아웃 단위로 자동 비워지도록 st.session_state 안에 (history_id, answer_id)별로 녹음을 캐시한다.
    audio_cache = st.session_state.setdefault("history_audio_cache", {})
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
                cache_key = (history_id, answer.answer_id)
                if cache_key not in audio_cache:
                    audio_cache[cache_key] = gateway.request("GET", f"{path}/audio/{answer.answer_id}").content
                clips[answer.clip_id] = audio_cache[cache_key]
            render_answer_card(answer, label, status=None, feedback=feedback.get(answer.answer_id),
                               clip_store=clips, missing_feedback="피드백 미생성")
            if i and answer.answer_id not in feedback and st.button("이 꼬리답변 피드백 받기", key="feedback_" + answer.answer_id):
                gateway.request("POST", f"{path}/answers/{answer.answer_id}/feedback", timeout=COACHING_HTTP_TIMEOUT)
                st.rerun()
    render_comparisons(HistoryResultProvider(gateway, history_id), item["retry_comparisons"], answers)
