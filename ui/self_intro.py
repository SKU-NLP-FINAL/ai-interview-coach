"""1분 자기소개 전용 표시 규칙 (순수 함수, Streamlit 미사용).

출처:
- 개발계획서 1쪽 "2 질문 준비" — 1번은 1분 자기소개
- 개발계획서 2쪽 "문항별 결과 예시"(01 1분 자기소개 · 58초 · IT 기술영업),
  "측정 기준"(발화 속도는 오디오 시간을 측정)
- docs/data-contract.md "질문 B → D → C"(Q01 1분 자기소개, Q02 지원 동기, Q03 강점과 약점 순)

사용처: ui.interview.render_interview(), ui.results.render_results()
화면 표시용 기준만 담는다. 평가·집계 규칙은 B·D 쪽에 둔다(DDD).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from ui.models import ConfirmedAnswer, Question

SELF_INTRO_SECONDS = 60
"""1분 자기소개 권장 시간(초). 출처: 개발계획서 1쪽 "1번은 1분 자기소개"."""

_TIME_TOLERANCE = 10
"""권장 시간 ± 허용 폭(초). 화면 안내용 값이며 평가 기준이 아니다."""

BadgeColor = Literal["green", "orange", "red"]
"""time_status()가 돌려주는 st.badge 색(Streamlit color 인자의 부분 집합)."""


def self_intro_question(questions: Sequence[Question]) -> Question | None:
    """기본 질문 목록에서 1분 자기소개 문항을 찾는다.

    ID("Q01")를 하드코딩하지 않고 목록의 첫 항목으로 본다(SOLID 의존 역전 — 구현체의 ID 규칙에 기대지 않음).
    근거: ui.ports.QuestionProvider.list_questions() "첫 항목은 1분 자기소개", data-contract 질문 순서.
    입력: questions — QuestionProvider.list_questions()의 기본 질문 목록
    출력: 첫 기본 질문(Question), 목록이 비면 None
    """
    return questions[0] if questions else None


def time_status(seconds: int) -> tuple[str, BadgeColor]:
    """답변 시간이 1분 권장 시간에 맞는지 화면 라벨로 바꾼다.

    입력: seconds — ConfirmedAnswer.duration_seconds(음성 답변의 오디오 초)
    출력: (라벨, st.badge 색) — 50~70초 ("적정", "green"), 50초 미만 ("짧음", "orange"), 70초 초과 ("초과", "red")
    """
    if seconds < SELF_INTRO_SECONDS - _TIME_TOLERANCE:
        return "짧음", "orange"
    if seconds > SELF_INTRO_SECONDS + _TIME_TOLERANCE:
        return "초과", "red"
    return "적정", "green"


def latest_intro_answer(answers: Sequence[ConfirmedAnswer], intro_id: str) -> ConfirmedAnswer | None:
    """결과 카드에 보여 줄 1분 자기소개 답변: 가장 최근에 제출한 1분 자기소개 기본 답변.

    결과 화면 본문은 집계 여부와 관계없이 최근 시도를 보여 준다(동욱님 결정, 2026-12-09). 집계에 쓰이는 이전 시도는
    ui.results의 "이전 시도 보기" 창에서 "집계 반영"으로 보여 주므로 여기서는 집계 목록을 보지 않는다(재리뷰 2026-12-09 4번).
    출처: data-contract "재연습과 실패 처리"(다시 답하면 question_id 유지 + 새 attempt_id).
    연관 함수: ui.results.split_attempts()가 고른 최근 시도 목록을 받는다, ui.results._render_intro_card()
    입력:
        answers: 확정 답변(제출 순서). 결과 화면에서는 split_attempts()의 최근 시도 목록
        intro_id: self_intro_question()의 question_id
    출력: 마지막 1분 자기소개 답변, 없으면 None
    """
    return next((a for a in reversed(answers) if a.question_id == intro_id), None)


def speech_rate(text: str, seconds: int) -> int | None:
    """발화 속도(공백 제외 글자 수 / 분)를 계산한다.

    출처: 개발계획서 2쪽 "측정 기준" — 발화 속도를 표시할 때는 오디오 시간을 측정한다.
    입력: text — ConfirmedAnswer.confirmed_text, seconds — ConfirmedAnswer.duration_seconds
    출력: 분당 글자 수(반올림 정수). 시간이 0 이하(텍스트 답변)면 None
    """
    if seconds <= 0:
        return None
    chars = len(re.sub(r"\s", "", text))
    return round(chars * 60 / seconds)
