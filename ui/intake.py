"""1단계 자료 입력 화면.

출처:
- 개발계획서 1쪽 "1 자료 입력" — 텍스트형 PDF 업로드, 지원 직무 입력, 채용공고 주요 업무는 선택 입력,
  추출한 페이지를 미리 보고 누락을 보완한다.
- data-contract.md "입력 C → D" — session_id, target_role(필수), job_description(선택, 없으면 None).
"""

from __future__ import annotations

import uuid

import streamlit as st

from ui.models import IntakeSubmission, SessionInput


def new_session_id() -> str:
    """입력: 없음 / 출력: 회차 식별자 문자열(예: "S-1a2b3c4d")."""
    return f"S-{uuid.uuid4().hex[:8]}"


def render_intake() -> IntakeSubmission | None:
    """자료 입력 폼을 그리고 제출되면 결과를 돌려준다.

    입력: 없음(사용자 화면 입력)
    출력: 제출 성공 시 IntakeSubmission, 아직 제출 전이거나 직무가 비었으면 None
    연결: app.py가 결과를 SessionStarter.start_session()에 넘긴다.
    """
    st.title("자기소개서 기반 AI 모의면접")
    st.caption("지원 직무와 자기소개서로 예상 질문 10개를 준비하고, 질문마다 답변을 연습합니다.")

    with st.form("intake_form"):
        role = st.text_input("지원 직무", key="intake_role", placeholder="예: IT 기술영업")
        job_description = st.text_area(
            "채용공고 주요 업무 (선택)",
            key="intake_jd",
            placeholder="채용공고의 주요 업무를 붙여 넣으면 질문에 반영합니다.",
        )
        pdf = st.file_uploader("자기소개서 PDF (텍스트형)", type=["pdf"], key="intake_pdf")
        submitted = st.form_submit_button("질문 준비", type="primary", icon=":material/arrow_forward:")

    # TODO(A 연결): A의 페이지 목록을 받아 페이지별 미리보기와 누락 보완 편집을 이 자리에 둔다.
    st.info("PDF 페이지 미리보기와 누락 보완은 PDF 분석(A) 연결 후 제공됩니다. 지금은 샘플 질문으로 진행합니다.")

    if not submitted:
        return None
    target_role = role.strip()
    if not target_role:  # 브라우저 검증과 별개로 서버에서 다시 확인한다
        st.error("지원 직무를 입력해 주세요.", title="입력이 필요합니다")
        return None
    return IntakeSubmission(
        session_input=SessionInput(
            session_id=new_session_id(),
            target_role=target_role,
            job_description=job_description.strip() or None,
        ),
        pdf_bytes=pdf.getvalue() if pdf is not None else None,
    )
