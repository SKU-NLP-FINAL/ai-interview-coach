"""2~3단계 면접 진행 화면: 질문 → 기본 답변 → 꼬리질문 → 답변, 문항 이동, 중간 종료.

출처:
- 개발계획서 1쪽 "2 질문 준비"(1번은 1분 자기소개), "3 영상 답변"
- 분담표 C "고정 질문으로 기본·꼬리 답변을 각각 녹음하고 수정·확정한다."
- 분담표 D "10문항과 중간 종료를 실행한다."
"""

from __future__ import annotations

from collections.abc import Callable, MutableMapping

import streamlit as st

from services.speech import Transcriber
from ui.answer_input import render_answer_input
from ui.models import Question
from ui.ports import AnswerRecorder, QuestionProvider

INDEX_KEY = "iv_index"


def _move(delta: int, total: int) -> None:
    """[콜백] 문항 이동. 입력: delta(+1/-1), total(문항 수) / 출력: 없음(st.session_state[INDEX_KEY] 변경)."""
    current = st.session_state.get(INDEX_KEY, 0)
    st.session_state[INDEX_KEY] = min(max(current + delta, 0), total - 1)


def _follow_up_for(answer_id: str, provider: QuestionProvider) -> Question | None:
    """확정 답변의 꼬리질문을 한 번만 받아 보관한다(B 연결 후 LLM 호출이 재실행마다 반복되지 않도록).

    입력: answer_id, provider(QuestionProvider) / 출력: 꼬리질문 Question 또는 None
    """
    cache_key = f"fu_{answer_id}"
    if cache_key not in st.session_state:
        st.session_state[cache_key] = provider.next_follow_up(answer_id)
    return st.session_state[cache_key]


def render_interview(
    provider: QuestionProvider,
    recorder: AnswerRecorder,
    transcriber: Transcriber,
    clip_store: MutableMapping[str, bytes],
    *,
    on_finish: Callable[[], None],
) -> None:
    """면접 진행 화면을 그린다.

    입력:
        provider: QuestionProvider(list_questions, next_follow_up)
        recorder: AnswerRecorder(issue_ids, submit_answer)
        transcriber: Transcriber
        clip_store: clip_id → 녹음 바이트 저장소
        on_finish: "면접 종료"를 누르면 부를 콜백(app.py가 결과 화면으로 전환)
    출력: 없음(화면)
    """
    questions = provider.list_questions()
    if not questions:
        st.error("준비된 질문이 없습니다.", title="질문을 불러오지 못했습니다")
        return
    total = len(questions)
    index = min(st.session_state.setdefault(INDEX_KEY, 0), total - 1)
    question = questions[index]

    st.progress((index + 1) / total, text=f"문항 {index + 1} / {total}")
    with st.container(border=True):
        st.subheader(f"{question.question_id} · {question.topic}")
        st.markdown(question.text)
        base = render_answer_input(
            question, recorder, transcriber, clip_store, key_prefix=f"ans_{question.question_id}"
        )

    if base is not None:
        follow_up = _follow_up_for(base.answer_id, provider)
        if follow_up is not None:
            with st.container(border=True):
                st.subheader(f"꼬리질문 · {question.question_id}")
                st.markdown(follow_up.text)
                render_answer_input(
                    follow_up, recorder, transcriber, clip_store, key_prefix=f"ans_{base.answer_id}_fu"
                )

    with st.container(horizontal=True):
        st.button(
            "이전 문항",
            key="iv_prev",
            icon=":material/arrow_back:",
            disabled=index == 0,
            on_click=_move,
            args=(-1, total),
        )
        st.button(
            "다음 문항",
            key="iv_next",
            icon=":material/arrow_forward:",
            disabled=index == total - 1,
            on_click=_move,
            args=(1, total),
        )
        st.button("면접 종료", key="iv_finish", icon=":material/flag:", on_click=on_finish)
