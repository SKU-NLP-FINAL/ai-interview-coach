"""4~5단계 결과 화면: 진행률, 반복 표현, 답변별 녹음·확정문·코칭.

출처:
- 개발계획서 1쪽 "4 문항별 코칭", "5 결과와 재연습"
- 개발계획서 2쪽 "답변 피드백과 결과 화면" — 잘한 점·보완할 점, 표현 반복
- data-contract.md "집계 D → C", "반복 표현 D → C", "코칭 B → D → C"

TODO(다음 PR): 1분 자기소개 카드(첫 문장·재연습 문장), 인용 클릭 시 해당 영상 재생, 시도별 영상 다운로드.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

import streamlit as st

from ui.models import ConfirmedAnswer, Feedback, Question
from ui.ports import ResultProvider


def is_follow_up(answer: ConfirmedAnswer, topics: Mapping[str, str]) -> bool:
    """꼬리질문 답변인지 판단한다.

    기본 질문 목록에 없는 question_id를 꼬리질문으로 본다. 특정 구현의 ID 규칙(예: "-F1")에 기대지 않아
    D의 실제 구현으로 바꿔도 화면이 그대로 동작한다(SOLID 의존 역전).
    입력: answer, topics(기본 질문 question_id → topic) / 출력: 꼬리질문 답변이면 True
    """
    return answer.question_id not in topics


def _answer_title(answer: ConfirmedAnswer, topics: Mapping[str, str]) -> str:
    """입력: answer, topics(question_id → topic) / 출력: 카드 제목(예: "Q01 · 자기소개", "Q01-F1 · 꼬리질문")."""
    topic = "꼬리질문" if is_follow_up(answer, topics) else topics[answer.question_id]
    return f"{answer.question_id} · {topic}"


def render_results(
    results: ResultProvider,
    questions: Sequence[Question],
    clip_store: Mapping[str, bytes],
    *,
    on_back: Callable[[], None],
) -> None:
    """결과 화면을 그린다.

    입력:
        results: ResultProvider(list_answers, get_feedback, get_result)
        questions: 기본 질문 목록(제목 표시용)
        clip_store: clip_id → 녹음 바이트(재생용)
        on_back: "면접으로 돌아가기" 콜백
    출력: 없음(화면)
    """
    result = results.get_result()
    answers = results.list_answers()
    feedback_by_answer: dict[str, Feedback] = {f.answer_id: f for f in results.get_feedback()}
    topics = {q.question_id: q.topic for q in questions}
    selected = set(result.selected_answer_ids)

    st.title("면접 결과")
    st.metric("완료한 기본 문항", f"{result.completed_questions} / {result.total_questions}")

    st.subheader("여러 답변에서 반복된 표현")
    # 어디부터를 반복으로 볼지는 D 집계가 정한다. 화면은 받은 결과를 그대로 보여 준다(DDD: 규칙은 도메인 쪽).
    if result.repeated_phrases:
        st.table(
            [
                {"표현": p.phrase, "횟수": p.occurrences, "문항": ", ".join(p.question_ids)}
                for p in result.repeated_phrases
            ],
            alt="여러 답변의 원본 전사에서 반복된 표현과 나온 문항",
        )
    else:
        st.caption("반복된 표현이 없습니다.")

    st.subheader("답변별 기록")
    if not answers:
        st.info("확정한 답변이 없습니다.")
    for answer in answers:
        with st.container(border=True):
            st.markdown(f"**{_answer_title(answer, topics)}**")
            mode = "음성" if answer.input_mode == "voice" else "텍스트"
            is_previous = not is_follow_up(answer, topics) and answer.answer_id not in selected
            status = " · 집계 제외" if is_previous else ""
            st.caption(f"{answer.duration_seconds}초 · {mode}{status}")
            if answer.clip_id and answer.clip_id in clip_store:
                st.audio(
                    clip_store[answer.clip_id],
                    format="audio/wav",
                    alt=f"{answer.question_id} 답변 녹음 (확정문은 아래에 표시)",
                )
            st.markdown(f"> {answer.confirmed_text}")
            feedback = feedback_by_answer.get(answer.answer_id)
            if feedback is None:
                st.caption("코칭은 질문·코칭(B) 연결 후 표시됩니다.")
            else:
                st.markdown(f"**잘한 점** {feedback.strength}")
                st.markdown(f"**보완할 점** {feedback.improvement}")
                st.caption(f"근거 발언: “{feedback.quote}”")

    if result.retry_question_id:
        st.info(f"다시 연습할 질문: {result.retry_question_id}")
    st.button("면접으로 돌아가기", key="res_back", icon=":material/arrow_back:", on_click=on_back)
