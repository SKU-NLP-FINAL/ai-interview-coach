"""ui.results의 최근/이전 시도 분리와 집계 표시 규칙 테스트(순수 함수 + 이전 시도 창 AppTest).

출처:
- data-contract.md "재연습과 실패 처리"(다시 답하면 question_id 유지 + 새 attempt_id),
  "한 기본 문항의 연속 대화는 같은 시도 ID를 쓴다", "결과 D → C"(기본 문항별 최신 완료 시도의 기본 답변 ID)
- 동욱님 요청(2026-12-09) "출력 시 최근에 입력한 하나만", "이전 시도 저장 위치 안내 창", 코드 리뷰(2026-12-09)
대상 함수:
- ui.results.split_attempts(answers, topics) → (최근 시도 답변 목록, 이전 시도 답변 목록)
- ui.results.is_excluded(answer, topics, selected) → "집계 제외" 표시 여부, is_counted(...) → 집계 반영 여부(짝 함수)
- ui.results.counted_previous_questions(previous, topics, selected) → 이전 시도가 집계되는 문항 ID(창 펼침 근거)
- ui.results.count_status(answer, topics, selected, in_previous_window=) → 카드 캡션의 짧은 집계 표시
- ui.results.counted_elsewhere_note(answer, topics, selected, counted_questions) → 본문 카드 아래 줄 안내
- ui.results.previous_attempt_count(previous, topics) → 이전 시도 창 제목 건수(꼬리 답변 제외)
- ui.results._render_previous_attempts(...) → st.expander(expanded=...) 호출(3차 리뷰 2026-12-09 1번)
- ui.results.phrase_question_labels(question_ids, answers, topics) → 반복 표현 표 "문항" 칸(꼬리질문 UUID 비노출)
"""

from __future__ import annotations

import pytest
from streamlit.testing.v1 import AppTest

from ui.models import ConfirmedAnswer
from ui.results import (
    COUNTED_ELSEWHERE_NOTE,
    count_status,
    counted_elsewhere_note,
    FOLLOW_UP_FALLBACK_LABEL,
    counted_previous_questions,
    is_counted,
    is_excluded,
    phrase_question_labels,
    previous_attempt_count,
    split_attempts,
)

TOPICS = {"Q01": "1분 자기소개", "Q02": "지원 동기", "Q03": "강점과 약점"}


def _answer(answer_id: str, question_id: str, attempt_id: str, mode: str = "text") -> ConfirmedAnswer:
    """입력: answer_id, question_id(꼬리질문이면 TOPICS에 없는 ID), attempt_id, 입력 방식 / 출력: 테스트용 ConfirmedAnswer."""
    return ConfirmedAnswer(
        question_id=question_id, attempt_id=attempt_id, answer_id=answer_id,
        clip_id=f"CL-{answer_id}" if mode == "voice" else None,
        duration_seconds=1 if mode == "voice" else 0,
        raw_transcript=answer_id, confirmed_text=answer_id, input_mode=mode,
    )


def test_latest_keeps_only_most_recent_attempt_regardless_of_mode():
    """텍스트로 답한 뒤 음성으로 다시 답하면 음성 답변만 최근 시도에 남고, 다른 문항은 그대로다.

    입력: [Q01 텍스트(T1), Q01 음성(T2), Q02 기본(T3), Q02 꼬리(T3)]
    출력: 최근 = [Q01 음성, Q02 기본, Q02 꼬리](제출 순서), 이전 = [Q01 텍스트]
    """
    text = _answer("A1", "Q01", "T1", "text")
    voice = _answer("A2", "Q01", "T2", "voice")
    q2 = _answer("B1", "Q02", "T3")
    q2_fu = _answer("B2", "fu-uuid", "T3")

    assert split_attempts([text, voice, q2, q2_fu], TOPICS) == ([voice, q2, q2_fu], [text])


def test_previous_attempt_follow_ups_move_with_their_attempt():
    """이전 시도의 꼬리 답변도 본문에서 빠지고 이전 시도 쪽으로 간다(같은 attempt_id).

    입력: [Q01 기본(T1), 꼬리1(T1), Q01 기본(T2)]
    출력: 최근 = [Q01 기본(T2)], 이전 = [Q01 기본(T1), 꼬리1(T1)]
    """
    old_base = _answer("A1", "Q01", "T1")
    old_fu = _answer("A2", "fu-1", "T1")
    new_base = _answer("A3", "Q01", "T2")

    assert split_attempts([old_base, old_fu, new_base], TOPICS) == ([new_base], [old_base, old_fu])


def test_no_retry_means_no_previous_attempts():
    """다시 답한 문항이 없으면 본문은 전체, 이전 시도는 빈 목록이다.

    입력: [Q01 기본(T1), 꼬리1(T1), Q02 기본(T2)]
    출력: (입력 그대로, [])
    """
    answers = [_answer("A1", "Q01", "T1"), _answer("A2", "fu-1", "T1"), _answer("B1", "Q02", "T2")]

    assert split_attempts(answers, TOPICS) == (answers, [])


def test_is_excluded_follows_selected_ids_and_never_marks_follow_ups():
    """완료 Q02를 다시 답하다 멈춘 경우: D는 이전 완료 시도를 집계하므로 그 기본 답변은 집계 제외가 아니다.

    입력: selected = {"B1"}(이전 완료 시도의 기본 답변), 새 기본 답변 B3, 꼬리 답변 B2
    출력: B1 → False(집계 반영), B3 → True(집계 제외), B2 → False(꼬리 답변은 표시하지 않음, selected와 무관)
    """
    selected = {"B1"}
    counted_base = _answer("B1", "Q02", "T1")
    follow_up = _answer("B2", "fu-1", "T1")
    new_base = _answer("B3", "Q02", "T2")

    assert is_excluded(counted_base, TOPICS, selected) is False
    assert is_excluded(new_base, TOPICS, selected) is True
    assert is_excluded(follow_up, TOPICS, selected) is False
    assert is_excluded(follow_up, TOPICS, set()) is False
    # 짝 함수: 기본 답변은 is_counted / is_excluded 중 정확히 하나, 꼬리 답변은 둘 다 아니다
    assert is_counted(counted_base, TOPICS, selected) is True
    assert is_counted(new_base, TOPICS, selected) is False
    assert is_counted(follow_up, TOPICS, selected) is False


def test_counted_previous_questions_decides_expander():
    """이전 시도 창 펼침 근거: 이전 시도 중 집계되는 기본 답변의 문항 ID.

    입력: 이전 시도 [Q01 미집계 기본(A1), Q02 집계 기본(B1), Q02 꼬리(B2)], selected = {"B1"} 또는 빈 집합
    출력: {"Q02"}(창 펼침), 빈 집합(창 접힘)
    """
    previous = [_answer("A1", "Q01", "T1"), _answer("B1", "Q02", "T2"), _answer("B2", "fu-1", "T2")]

    assert counted_previous_questions(previous, TOPICS, {"B1"}) == {"Q02"}
    assert counted_previous_questions(previous, TOPICS, set()) == set()


def test_previous_attempt_count_ignores_follow_ups():
    """이전 시도 창 제목 건수는 기본 답변(=시도)만 센다(동욱님 결정 2026-12-09 "기본 답변만 세기").

    입력: 이전 시도 [Q01 기본(T1), Q01 기본(T2), 꼬리1(T2)] / 빈 목록 / 꼬리 답변만
    출력: 2 / 0 / 0
    """
    previous = [_answer("A1", "Q01", "T1"), _answer("A2", "Q01", "T2"), _answer("A3", "fu-1", "T2")]

    assert previous_attempt_count(previous, TOPICS) == 2
    assert previous_attempt_count([], TOPICS) == 0
    assert previous_attempt_count([_answer("A3", "fu-1", "T2")], TOPICS) == 0


def test_count_status_covers_main_and_previous_window():
    """카드 캡션의 짧은 집계 표시: 본문/이전 시도 창에 따라 하나의 문자열을 정한다.

    입력: selected = {"B1"}, 이전 집계 기본 B1, 꼬리 B2, 새 미완료 기본 B3
    출력: 본문 B3 → "집계 제외", 창 B1 → "집계 반영", 창 B2 → None, 본문 집계 기본 B1 → None
    """
    selected = {"B1"}
    counted_base = _answer("B1", "Q02", "T1")
    follow_up = _answer("B2", "fu-1", "T1")
    new_base = _answer("B3", "Q02", "T2")

    assert count_status(new_base, TOPICS, selected, in_previous_window=False) == "집계 제외"
    assert count_status(counted_base, TOPICS, selected, in_previous_window=True) == "집계 반영"
    assert count_status(follow_up, TOPICS, selected, in_previous_window=True) is None
    assert count_status(counted_base, TOPICS, selected, in_previous_window=False) is None


def test_counted_elsewhere_note_only_for_excluded_answer_of_counted_question():
    """본문 카드 아래 줄 안내: 집계에서 빠진 최근 시도이고, 같은 문항의 이전 시도가 집계될 때만 붙는다(3차 리뷰 3번).

    입력: selected = {"B1"}, counted_questions = {"Q02"}, 새 미완료 Q02 기본 B3, 미완료 Q03 기본 C1, 꼬리 B4
    출력: B3 → COUNTED_ELSEWHERE_NOTE, C1 → None(이전 시도 없음), B4 → None(꼬리 답변)
    """
    selected, counted_questions = {"B1"}, {"Q02"}

    assert counted_elsewhere_note(_answer("B3", "Q02", "T2"), TOPICS, selected, counted_questions) == COUNTED_ELSEWHERE_NOTE
    assert counted_elsewhere_note(_answer("C1", "Q03", "T3"), TOPICS, selected, counted_questions) is None
    assert counted_elsewhere_note(_answer("B4", "fu-2", "T2"), TOPICS, selected, counted_questions) is None


def test_phrase_question_labels_hide_follow_up_uuid():
    """반복 표현 표 "문항" 칸: 기본 문항 ID는 그대로, 꼬리질문 UUID는 "Q02 - 꼬리질문 n", 모르는 ID는 대체 이름.

    출처: data-contract "결과 D → C"(2026-12-09 갱신, 꼬리답변 발화의 질문 ID 포함), 동욱님 요청(2026-12-08) "UUID 비노출".
    입력: question_ids = ("Q02", 꼬리1 UUID, 꼬리2 UUID, 모르는 UUID), Q02 기본·꼬리1·꼬리2 답변(같은 시도)
    출력: "Q02, Q02 - 꼬리질문 1, Q02 - 꼬리질문 2, 꼬리질문"
    """
    fu1, fu2 = "11111111-0000-0000-0000-000000000000", "22222222-0000-0000-0000-000000000000"
    answers = [_answer("B1", "Q02", "T1"), _answer("B2", fu1, "T1"), _answer("B3", fu2, "T1")]
    unknown = "99999999-0000-0000-0000-000000000000"

    shown = phrase_question_labels(("Q02", fu1, fu2, unknown), answers, TOPICS)
    assert shown == f"Q02, Q02 - 꼬리질문 1, Q02 - 꼬리질문 2, {FOLLOW_UP_FALLBACK_LABEL}"


def _previous_window_script(selected_ids):
    """AppTest.from_function용 스크립트: st.expander 호출 인자를 기록하면서 ui.results._render_previous_attempts()를 그린다.

    입력: selected_ids(SessionResult.selected_answer_ids로 쓸 answer_id 목록)
    출력: 없음(화면). st.session_state["expander_kwargs"]에 st.expander 키워드 인자를 남긴다.
    """
    import streamlit as st

    from ui.models import ConfirmedAnswer
    from ui.results import _render_previous_attempts

    original = st.expander

    def spy(label, **kwargs):
        """입력: st.expander 인자 / 출력: 원래 expander(인자는 세션 상태에 기록)."""
        st.session_state["expander_kwargs"] = kwargs
        return original(label, **kwargs)

    previous = [ConfirmedAnswer("Q02", "T1", "B1", None, 0, "원본", "이전 답변", "text"),
                ConfirmedAnswer("fu-1", "T1", "B2", None, 0, "원본", "이전 꼬리", "text")]
    st.expander = spy
    try:
        _render_previous_attempts(previous, {"Q02": "지원 동기"}, set(selected_ids), {}, {})
    finally:
        st.expander = original


@pytest.mark.parametrize(("selected_ids", "expanded"), [(["B1"], True), ([], False)])
def test_previous_window_passes_expanded_to_expander(selected_ids, expanded):
    """_render_previous_attempts: 집계되는 이전 시도가 있으면 st.expander(expanded=True), 없으면 False로 부른다.

    입력: selected_ids = ["B1"](이전 Q02 기본 집계) 또는 [](집계 없음)
    출력: 기록된 expanded 인자 True / False (3차 리뷰 2026-12-09 1번: 판단 결과가 실제 창에 전달되는지)
    """
    at = AppTest.from_function(_previous_window_script, args=(selected_ids,)).run()
    assert not at.exception
    assert at.session_state["expander_kwargs"]["expanded"] is expanded
