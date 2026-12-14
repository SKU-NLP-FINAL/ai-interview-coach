"""4~5단계 결과 화면: 진행률, 답변별 기록(1분 자기소개 카드 먼저)·녹음·확정문·코칭, 하단에 반복 표현.

출처:
- 개발계획서 1쪽 "4 문항별 코칭", "5 결과와 재연습"
- 개발계획서 2쪽 "답변 피드백과 결과 화면" — 잘한 점·보완할 점, 표현 반복
- data-contract.md "집계 D → C", "반복 표현 D → C", "코칭 B → D → C"
- 개발계획서 2쪽 "문항별 결과 예시" — 1분 자기소개 카드(문항·시간·직무, 잘한 점, 보완할 점, 재연습 문장)

TODO(영상 PR, feat/video-recording): 인용 클릭 시 해당 영상 재생, 시도별 영상 다운로드.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence

import streamlit as st
from requests import RequestException

from ui.interview import position_label
from ui.models import ConfirmedAnswer, Feedback, Question
from ui.ports import ResultProvider, RetryEvaluator
from ui.self_intro import (
    SELF_INTRO_SECONDS,
    latest_intro_answer,
    self_intro_question,
    speech_rate,
    time_status,
)


def is_follow_up(answer: ConfirmedAnswer, topics: Mapping[str, str]) -> bool:
    """꼬리질문 답변인지 판단한다.

    기본 질문 목록에 없는 question_id를 꼬리질문으로 본다. 특정 구현의 ID 규칙(예: "-F1")에 기대지 않아
    D의 실제 구현으로 바꿔도 화면이 그대로 동작한다(SOLID 의존 역전).
    입력: answer, topics(기본 질문 question_id → topic) / 출력: 꼬리질문 답변이면 True
    """
    return answer.question_id not in topics


def _latest_attempt_ids(answers: Sequence[ConfirmedAnswer], topics: Mapping[str, str]) -> set[str]:
    """기본 문항마다 가장 최근 시도의 attempt_id를 모은다(순수 함수).

    문항당 하나의 변수(latest[question_id])에 최근 시도를 담는다. 입력 방식(input_mode: voice/text/앞으로 video)은
    보지 않으므로 어떤 방식으로 답했든 마지막에 확정한 시도 하나만 남는다.
    출처: data-contract "재연습과 실패 처리"(다시 답하면 question_id 유지 + 새 attempt_id),
          동욱님 요청(2026-12-09) "출력 시 최근에 입력한 하나만".
    연관 함수: is_follow_up(answer, topics) → bool, split_attempts()
    입력: answers(ResultProvider.list_answers() 결과, 제출 순서), topics(기본 질문 question_id → topic)
    출력: 최근 시도의 attempt_id 집합(기본 문항당 하나)
    """
    latest: dict[str, str] = {}  # 기본 question_id → 최근 attempt_id. 제출 순서라 뒤의 시도가 덮어쓴다.
    for answer in answers:
        if not is_follow_up(answer, topics):
            latest[answer.question_id] = answer.attempt_id
    return set(latest.values())


def split_attempts(
    answers: Sequence[ConfirmedAnswer], topics: Mapping[str, str]
) -> tuple[list[ConfirmedAnswer], list[ConfirmedAnswer]]:
    """확정 답변을 (결과 본문에 보여 줄 최근 시도, "이전 시도 보기" 창에 보여 줄 이전 시도)로 한 번에 나눈다(순수 함수).

    최근 시도: 기본 문항마다 가장 최근 시도의 기본 답변과 그 시도의 꼬리 답변. 꼬리 답변은 기본 답변과 같은 attempt_id를
    쓰므로(data-contract "한 기본 문항의 연속 대화는 같은 시도 ID를 쓴다") 이전 시도의 꼬리 답변은 함께 이전 시도로 간다.
    한 번의 계산으로 나누므로 두 목록은 겹치지 않고 합치면 answers 전체다(같은 카드 key 중복·누락 방지, 리뷰 2026-12-09).
    이전 답변은 D에 그대로 남는다(표시만 나눈다).
    출처: 동욱님 요청(2026-12-09) "출력 시 최근에 입력한 하나만", "이전 시도 저장 위치 안내 창".
    연관 함수: _latest_attempt_ids(), render_results(), _render_previous_attempts(), answer_labels()
    입력: answers(ResultProvider.list_answers() 결과, 제출 순서), topics(기본 질문 question_id → topic)
    출력: (최근 시도 답변 목록, 이전 시도 답변 목록) — 둘 다 제출 순서 유지, 다시 답한 문항이 없으면 이전 목록은 빈 목록
    """
    keep = _latest_attempt_ids(answers, topics)
    latest: list[ConfirmedAnswer] = []
    previous: list[ConfirmedAnswer] = []
    for answer in answers:
        (latest if answer.attempt_id in keep else previous).append(answer)
    return latest, previous


def is_excluded(answer: ConfirmedAnswer, topics: Mapping[str, str], selected: Collection[str]) -> bool:
    """카드에 "집계 제외"를 붙일지 판단한다(순수 함수). 본문·1분 자기소개 카드·이전 시도 창이 같은 규칙을 쓴다.

    D는 기본 문항마다 꼬리질문까지 마친 최신 시도의 기본 답변만 집계한다. 그래서 다시 답한 시도가 미완료면
    이전 완료 시도가 계속 집계에 쓰인다. 꼬리 답변은 selected_answer_ids에 들어가지 않으므로 "집계 제외"를 붙이지 않는다.
    출처: data-contract "결과 D → C"(기본 문항별 최신 완료 시도의 기본 답변 ID), core.session.InterviewSession.get_result(),
          코드 리뷰(2026-12-09) 1·2번.
    연관 함수: is_follow_up(answer, topics) → bool, is_counted()(짝 함수), count_status()
    입력: answer, topics(기본 질문 question_id → topic), selected(SessionResult.selected_answer_ids)
    출력: 집계에서 빠진 기본 답변이면 True, 집계된 기본 답변이나 꼬리 답변이면 False
    """
    return not is_follow_up(answer, topics) and answer.answer_id not in selected


def is_counted(answer: ConfirmedAnswer, topics: Mapping[str, str], selected: Collection[str]) -> bool:
    """D 집계에 쓰이는 기본 답변인지 판단한다(순수 함수). is_excluded()의 짝: 기본 답변은 둘 중 정확히 하나다.

    출처: data-contract "결과 D → C"(selected_answer_ids는 기본 답변 ID), 코드 리뷰(2026-12-09 재리뷰) 2번, 3차 리뷰 4번.
    연관 함수: is_follow_up(), is_excluded(), counted_previous_questions(), count_status()
    입력: answer, topics(기본 질문 question_id → topic), selected(SessionResult.selected_answer_ids)
    출력: 집계된 기본 답변이면 True, 꼬리 답변이나 집계에서 빠진 기본 답변이면 False
    """
    return not is_follow_up(answer, topics) and answer.answer_id in selected


def counted_previous_questions(
    previous: Sequence[ConfirmedAnswer], topics: Mapping[str, str], selected: Collection[str]
) -> set[str]:
    """이전 시도 중 D 집계에 쓰이는 기본 답변의 문항 ID를 모은다(순수 함수).

    다시 답한 시도가 아직 미완료여서 이전 완료 시도가 집계되는 문항들이다. 비어 있지 않으면 이전 시도 창을 펼치고,
    그 문항의 본문 카드에 COUNTED_ELSEWHERE_NOTE를 붙인다(리뷰 2026-12-09 재리뷰 1·5번).
    출처: data-contract "결과 D → C"(기본 문항별 최신 완료 시도), core.session.InterviewSession.get_result().
    연관 함수: split_attempts() → previous, is_counted(), counted_elsewhere_note(), render_results(), _render_previous_attempts()
    입력: previous(이전 시도 답변), topics(기본 질문 question_id → topic), selected(SessionResult.selected_answer_ids)
    출력: 기본 question_id 집합, 집계되는 이전 시도가 없으면 빈 집합
    """
    return {a.question_id for a in previous if is_counted(a, topics, selected)}


def previous_attempt_count(previous: Sequence[ConfirmedAnswer], topics: Mapping[str, str]) -> int:
    """이전 시도 창 제목의 "N건"에 쓸 시도 수를 센다(순수 함수). 꼬리 답변은 세지 않는다.

    한 시도에는 기본 답변이 하나뿐이므로(data-contract "한 기본 문항의 연속 대화는 같은 시도 ID를 쓴다") 기본 답변 수가
    곧 시도 수다. 꼬리 답변까지 세면 "이전 시도 2번"이 "3건"으로 보였다.
    출처: 브라우저 결과 화면 확인(2026-12-09), 동욱님 결정 "기본 답변만 세기".
    연관 함수: split_attempts() → previous, is_follow_up(), _render_previous_attempts() → 창 제목
    입력: previous(이전 시도 답변), topics(기본 질문 question_id → topic)
    출력: 이전 시도의 기본 답변 수(0 이상 정수)
    """
    return sum(not is_follow_up(a, topics) for a in previous)


def count_status(
    answer: ConfirmedAnswer,
    topics: Mapping[str, str],
    selected: Collection[str],
    *,
    in_previous_window: bool,
) -> str | None:
    """카드 캡션에 붙일 짧은 집계 표시를 정한다(순수 함수). 화면의 모든 집계 표시가 이 함수 한 곳에서 나온다.

    출처: data-contract "결과 D → C", 코드 리뷰(2026-12-09) 1·2번, 재리뷰(2026-12-09) 2·3번.
    연관 함수: is_excluded(), is_counted(), render_answer_card(status=...). 긴 안내는 counted_elsewhere_note()가 따로 만든다.
    입력:
        answer: 확정 답변
        topics: 기본 질문 question_id → topic
        selected: SessionResult.selected_answer_ids
        in_previous_window: "이전 시도 보기" 창 안의 카드면 True(본문 카드는 표시 없음이 곧 집계 반영)
    출력: "집계 제외" / "집계 반영"(창 안 집계 답변) / None(표시 없음, 꼬리 답변 포함)
    """
    if is_excluded(answer, topics, selected):
        return "집계 제외"
    if in_previous_window and is_counted(answer, topics, selected):
        return "집계 반영"
    return None


COUNTED_ELSEWHERE_NOTE = "이 문항은 꼬리질문까지 마친 이전 시도가 집계에 쓰입니다. 아래 \"이전 시도 보기\"에서 확인하세요."
"""본문 카드 아래 줄에 따로 보여 주는 안내. 캡션 중간에 끼면 읽기 어려워 분리했다(3차 리뷰 2026-12-09 3번)."""


def counted_elsewhere_note(
    answer: ConfirmedAnswer,
    topics: Mapping[str, str],
    selected: Collection[str],
    counted_questions: Collection[str],
) -> str | None:
    """본문 카드에 "집계는 이전 시도"라는 안내를 붙일지 정한다(순수 함수).

    다시 답한 최근 시도가 아직 미완료여서 집계에서 빠졌고, 같은 문항의 이전 완료 시도가 대신 집계되는 경우에만 붙인다.
    출처: data-contract "결과 D → C"(기본 문항별 최신 완료 시도), 재리뷰(2026-12-09) 1번, 3차 리뷰(2026-12-09) 3번.
    연관 함수: is_excluded(), counted_previous_questions() → counted_questions, render_answer_card(note=...)
    입력:
        answer: 본문 카드의 확정 답변
        topics: 기본 질문 question_id → topic
        selected: SessionResult.selected_answer_ids
        counted_questions: counted_previous_questions() 결과(이전 시도가 집계되는 문항 ID)
    출력: COUNTED_ELSEWHERE_NOTE 또는 None
    """
    if is_excluded(answer, topics, selected) and answer.question_id in counted_questions:
        return COUNTED_ELSEWHERE_NOTE
    return None


FOLLOW_UP_FALLBACK_LABEL = "꼬리질문"
"""기본 답변을 찾지 못한 꼬리 답변의 표시 이름. D가 발급한 꼬리질문 ID(UUID)를 화면에 노출하지 않기 위한 대체값."""


def answer_labels(answers: Sequence[ConfirmedAnswer], topics: Mapping[str, str]) -> dict[str, str]:
    """확정 답변마다 화면에 보여 줄 이름을 만든다(순수 함수). 꼬리질문 ID 대신 "기본 질문 - 몇 번째 꼬리질문"을 쓴다.

    배경: D의 core.session.InterviewSession.add_follow_up()은 꼬리질문 question_id를 uuid4()로 발급한다.
    ID는 계약 값이라 바꾸지 않고, 표시만 C에서 바꾼다(데이터는 그대로).
    출처: data-contract "한 기본 문항의 연속 대화는 같은 시도 ID를 쓴다", "꼬리질문은 시도당 최대 2개",
          동욱님 요청(2026-12-08) "질문-몇번째 꼬리 질문".
    연관 함수: ui.interview.position_label(question_id, depth) → "Q01 - 꼬리질문 1"(사이드바와 같은 문자열)
    입력:
        answers: ResultProvider.list_answers()의 확정 답변(제출 순서)
        topics: 기본 질문 question_id → topic
    출력: answer_id → 표시 이름. 기본 답변 "Q01 · 1분 자기소개", 꼬리 답변 "Q01 - 꼬리질문 1",
          같은 시도의 기본 답변이 없으면 FOLLOW_UP_FALLBACK_LABEL
    """
    labels: dict[str, str] = {}
    base_of_attempt: dict[str, str] = {}  # attempt_id → 기본 질문 ID
    follow_up_count: dict[str, int] = {}  # attempt_id → 지금까지 나온 꼬리 답변 수
    for answer in answers:
        if not is_follow_up(answer, topics):
            labels[answer.answer_id] = f"{answer.question_id} · {topics[answer.question_id]}"
            base_of_attempt[answer.attempt_id] = answer.question_id
            follow_up_count[answer.attempt_id] = 0
            continue
        base_id = base_of_attempt.get(answer.attempt_id)
        if base_id is None:
            labels[answer.answer_id] = FOLLOW_UP_FALLBACK_LABEL
            continue
        follow_up_count[answer.attempt_id] += 1
        labels[answer.answer_id] = position_label(base_id, follow_up_count[answer.attempt_id])
    return labels


def phrase_question_labels(
    question_ids: Sequence[str], answers: Sequence[ConfirmedAnswer], topics: Mapping[str, str]
) -> str:
    """반복 표현 표의 "문항" 칸 문자열을 만든다(순수 함수). 꼬리질문 UUID 대신 "Q02 - 꼬리질문 1"을 쓴다.

    배경: D의 core.session.InterviewSession.get_result()는 선택된 시도의 기본·꼬리답변에서 표현을 세고,
          실제 발화가 나온 질문 ID(꼬리질문은 uuid4)를 question_ids에 담는다(data-contract "결과 D → C", 2026-12-09 갱신).
    출처: 동욱님 요청(2026-12-08) "UUID 비노출", PR #2 리뷰 대응(2026-12-09) 중 통합 브랜치 반영으로 발견.
    연관 함수: answer_labels(answers, topics) → answer_id별 표시 이름, render_results()의 반복 표현 표
    입력:
        question_ids: RepeatedPhrase.question_ids(기본 문항 ID 또는 꼬리질문 UUID)
        answers: ResultProvider.list_answers() 전체(제출 순서) — 꼬리질문 ID의 답변을 찾는 데 쓴다
        topics: 기본 질문 question_id → topic
    출력: ", "로 이은 문자열. 기본 문항은 ID 그대로, 꼬리질문은 answer_labels 이름, 답변을 못 찾으면 FOLLOW_UP_FALLBACK_LABEL
    """
    labels = answer_labels(answers, topics)
    by_question = {a.question_id: labels[a.answer_id] for a in answers if is_follow_up(a, topics)}
    shown = [qid if qid in topics else by_question.get(qid, FOLLOW_UP_FALLBACK_LABEL) for qid in question_ids]
    return ", ".join(shown)


def render_answer_card(
    answer: ConfirmedAnswer,
    label: str,
    *,
    status: str | None,
    feedback: Feedback | None,
    clip_store: Mapping[str, bytes],
    missing_feedback: str = "코칭은 질문·코칭(B) 연결 후 표시됩니다.",
    intro_details: str | None = None,
    note: str | None = None,
) -> None:
    """답변 한 건을 카드로 그린다. 1분 자기소개와 다른 문항이 같은 형태를 쓴다(동욱님 요청, 2026-12-08 "UI 통일").

    카드 구성(공통): 굵은 제목 → "N초 · 음성/텍스트[ · 집계 표시][ · 1분 자기소개 정보]" 캡션 → [집계 안내 캡션]
    → 녹음 → 확정문 인용 → 잘한 점·보완할 점·[재연습 문장]·근거 발언 (B 연결 전이면 안내 캡션).
    출처: 개발계획서 1쪽 "4 문항별 코칭", 2쪽 "문항별 결과 예시"; data-contract "피드백 B → D → C".
    연관 함수: answer_labels() → label, count_status() → status, counted_elsewhere_note() → note
    입력:
        answer: 확정 답변
        label: 카드 제목(answer_labels 결과, 예: "Q01 · 1분 자기소개", "Q02 - 꼬리질문 1")
        status: count_status() 결과("집계 제외", "집계 반영" 등), 표시할 것이 없으면 None
        feedback: 그 답변의 Feedback, B 연결 전이면 None
        clip_store: clip_id → 녹음 바이트(재생용)
        intro_details: 1분 자기소개 카드일 때 캡션 뒤에 붙일 정보(시간 판정·발화 속도·직무), 다른 문항이면 None
        note: 캡션 아래 별도 줄에 보여 줄 집계 안내(counted_elsewhere_note 결과), 없으면 None
    출력: 없음(카드 표시)
    """
    mode = "음성" if answer.input_mode == "voice" else "텍스트"
    caption = f"{answer.duration_seconds}초 · {mode}"
    if status:
        caption += f" · {status}"
    if intro_details:
        caption += f" · {intro_details}"
    with st.container(border=True, key=f"res_card_{answer.answer_id}"):
        st.markdown(f"**{label}**")
        st.caption(caption)
        if note:
            st.caption(note)
        if answer.clip_id and answer.clip_id in clip_store:
            st.audio(clip_store[answer.clip_id], format="audio/wav",
                     alt=f"{label} 답변 녹음 (확정문은 아래에 표시)")
        st.markdown(f"> {answer.confirmed_text}")
        if feedback is None:
            st.caption(missing_feedback)
            return
        st.markdown(f"**잘한 점** {feedback.strength}")
        st.markdown(f"**보완할 점** {feedback.improvement}")
        if feedback.retry_sentence:
            st.markdown(f"**재연습 문장** “{feedback.retry_sentence}”")
        st.caption(f"근거 발언: “{feedback.quote}”")


def _intro_details(answer: ConfirmedAnswer, target_role: str | None) -> str:
    """1분 자기소개 카드 캡션에 붙일 정보를 만든다(순수 함수).

    출처: 개발계획서 2쪽 "01 1분 자기소개 · 58초 · IT 기술영업", "측정 기준"(발화 속도는 오디오 시간).
    연관 함수: ui.self_intro.time_status(seconds) → (라벨, 색), speech_rate(text, seconds) → int | None
    입력: answer(1분 자기소개 확정 답변), target_role(지원 직무, 모르면 None)
    출력: 예) "권장 60초 대비 적정 · 분당 300자 · IT 기술영업", 텍스트 답변이면 "권장 60초 · IT 기술영업"
    """
    parts: list[str] = []
    if answer.input_mode == "voice":
        parts.append(f"권장 {SELF_INTRO_SECONDS}초 대비 {time_status(answer.duration_seconds)[0]}")
        rate = speech_rate(answer.confirmed_text, answer.duration_seconds)
        if rate is not None:
            parts.append(f"분당 {rate}자")
    else:
        parts.append(f"권장 {SELF_INTRO_SECONDS}초")
    if target_role:
        parts.append(target_role)
    return " · ".join(parts)


def _render_intro_card(
    question: Question,
    answer: ConfirmedAnswer | None,
    feedback: Feedback | None,
    clip_store: Mapping[str, bytes],
    target_role: str | None,
    *,
    status: str | None = None,
    note: str | None = None,
) -> None:
    """"답변별 기록"의 첫 카드인 1분 자기소개. 다른 답변 카드와 같은 형태(render_answer_card)로 그린다.

    출처: 개발계획서 2쪽 "문항별 결과 예시" — 문항·시간·직무, 잘한 점, 보완할 점, 재연습 문장(첫 문장 표시는 동욱님 요청으로 제거, 2026-12-08).
    연관 함수: ui.self_intro.latest_intro_answer()가 고른 답변, count_status() → status, counted_elsewhere_note() → note,
              render_answer_card(...), _intro_details(...)
    입력:
        question: 1분 자기소개 Question(self_intro_question 결과)
        answer: 표시할 확정 답변, 아직 답하지 않았으면 None
        feedback: 그 답변의 Feedback, B 연결 전이면 None
        clip_store: clip_id → 녹음 바이트(재생용)
        target_role: 지원 직무(SessionInput.target_role), 모르면 None
        status: count_status() 결과("집계 제외" 등), 표시할 것이 없으면 None
        note: counted_elsewhere_note() 결과(캡션 아래 별도 줄), 없으면 None
    출력: 없음(카드 표시)
    """
    label = f"{question.question_id} · {question.topic}"
    if answer is None:
        with st.container(border=True, key="res_card_intro_empty"):
            st.markdown(f"**{label}**")
            st.caption("1분 자기소개를 아직 답하지 않았습니다.")
        return
    render_answer_card(answer, label, status=status, feedback=feedback, clip_store=clip_store,
                       intro_details=_intro_details(answer, target_role), note=note)


PREVIOUS_ATTEMPTS_NOTICE = (
    "다시 답하기 전 답변도 이번 회차 기록에 저장되어 있습니다. "
    "집계에는 문항마다 꼬리질문까지 마친 가장 최근 시도가 쓰입니다."
)
"""이전 시도 창 안내 문구. 출처: data-contract "결과 D → C"(최신 완료 시도), 코드 리뷰(2026-12-09) 1번."""


def _render_previous_attempts(
    previous: Sequence[ConfirmedAnswer],
    topics: Mapping[str, str],
    selected: Collection[str],
    feedback_by_answer: Mapping[str, Feedback],
    clip_store: Mapping[str, bytes],
    *,
    follow_up_texts: Mapping[str, str] | None = None,
) -> None:
    """다시 답하기 전 답변이 어디에 저장되어 있는지 알려 주는 창. 펼치면 이전 시도 카드를 보여 준다.

    집계에 쓰이는 이전 시도가 있으면(다시 답한 시도가 아직 미완료) 숨기지 않도록 창을 펼쳐 두고, 그 카드에 "집계 반영"을 붙인다.
    출처: 동욱님 요청(2026-12-09) "답변 시도에 대한 저장을 어디서 확인할 수 있는지 안내하는 창",
          data-contract "재연습과 실패 처리"(이전 답변은 D에 남는다), "결과 D → C"(최신 완료 시도), 코드 리뷰(2026-12-09) 1·2번.
    연관 함수: split_attempts() → previous, counted_previous_questions() → 펼침 여부, previous_attempt_count() → 창 제목 건수,
              answer_labels() → 카드 제목,
              count_status() → 집계 표시, render_answer_card()
    입력:
        previous: 이전 시도 답변(제출 순서)
        topics: 기본 질문 question_id → topic
        selected: SessionResult.selected_answer_ids
        feedback_by_answer: answer_id → Feedback
        clip_store: clip_id → 녹음 바이트(재생용)
    출력: 없음(이전 시도가 없으면 아무것도 그리지 않는다)
    """
    if not previous:
        return
    labels = answer_labels(previous, topics)
    if follow_up_texts:
        for answer in previous:
            if answer.question_id in follow_up_texts:
                labels[answer.answer_id] += " · " + follow_up_texts[answer.question_id]
    expanded = bool(counted_previous_questions(previous, topics, selected))
    count = previous_attempt_count(previous, topics)  # 꼬리 답변은 빼고 시도 수만 센다
    with st.expander(f"이전 시도 {count}건 보기", icon=":material/history:", expanded=expanded):
        st.caption(PREVIOUS_ATTEMPTS_NOTICE)
        for answer in previous:
            render_answer_card(answer, labels[answer.answer_id],
                               status=count_status(answer, topics, selected, in_previous_window=True),
                               feedback=feedback_by_answer.get(answer.answer_id), clip_store=clip_store)


def render_comparisons(results: RetryEvaluator, comparisons, answers):
    """문항별 재연습 전후 비교 및 목표 기반 평가 결과 카드를 그린다.

    입력: results(RetryEvaluator), comparisons(retry_comparisons 목록), answers(ConfirmedAnswer 목록)
    출력: 없음(화면).
    출처: docs/retry-coaching-design.md, PR #11 리뷰 권장 10번.
    """
    by_id = {a.answer_id: a for a in answers}
    for pair in comparisons:
        with st.container(border=True):
            st.subheader(f"{pair['question_id']} · 재연습 전후 비교")
            for column, label, field in zip(st.columns(2), ("이전", "최근"), ("previous_answer_id", "current_answer_id")):
                column.caption(label + " 기본 답변")
                column.text(by_id[pair[field]].confirmed_text)
            metrics = pair["voice_metrics"]
            if metrics:
                st.write(f"음성 길이 · {metrics['previous_seconds']}초 → {metrics['current_seconds']}초")
                for p in metrics["phrases"]:
                    st.write(f"{p['phrase']} · {p['previous_count']}회 → {p['current_count']}회")
            goal = pair.get("practice_goal")
            if not goal:
                continue
            st.write("연습 목표 · " + goal["goal_text"])
            evaluation = pair.get("evaluation", {})
            status = evaluation.get("status")
            if status == "ready":
                st.write(f"{evaluation['change']} · {evaluation['previous_count']}/{evaluation['common']} → "
                         f"{evaluation['current_count']}/{evaluation['common']} (제외 {evaluation['excluded']}개)")
                for row in evaluation["conditions"]:
                    st.write(row["text"])
                    for field, label in (("previous", "이전"), ("current", "최근")):
                        verdict = row[field]
                        st.text(f"{label} · {verdict['status']} · {verdict['evidence']}")
                st.info("다음 연습 · " + evaluation["next_action"])
            elif status == "pending":
                st.info("평가 중입니다.")
                st.button("평가 상태 새로고침", key="refresh_" + pair["current_answer_id"])
            else:
                if status == "failed":
                    st.warning(evaluation["reason"])
                if st.button("평가 다시 시도" if status else "피드백 반영 확인", key="evaluate_" + pair["current_answer_id"]):
                    try:
                        results.evaluate(pair["current_answer_id"])
                    except (ValueError, RequestException) as exc:
                        st.warning(f"평가 요청을 완료하지 못했습니다. {exc}")
                    else:
                        st.rerun()


def render_results(
    results: ResultProvider,
    questions: Sequence[Question],
    clip_store: Mapping[str, bytes],
    *,
    on_back: Callable[[], None],
    target_role: str | None = None,
) -> None:
    """결과 화면을 그린다.

    입력:
        results: ResultProvider(list_answers, get_feedback, get_result)
        questions: 기본 질문 목록(제목 표시용, 첫 항목은 1분 자기소개)
        clip_store: clip_id → 녹음 바이트(재생용)
        on_back: "면접으로 돌아가기" 콜백
        target_role: 지원 직무(1분 자기소개 카드 머리글용), 모르면 None
    출력: 없음(화면). 순서: 제목·완료 수 → 답변별 기록(문항마다 최근 시도만: 1분 자기소개 카드 → 나머지 답변,
          제출 순서) → "이전 시도 N건 보기"(있을 때만, 집계에 쓰이는 이전 시도가 있으면 펼침·없으면 접힘)
          → 여러 답변에서 반복된 표현 → 재연습 안내·돌아가기 버튼(동욱님 요청, 2026-12-08)
    연관 함수: split_attempts(), counted_previous_questions(), count_status(), counted_elsewhere_note(), _render_intro_card(),
              render_answer_card(), _render_previous_attempts(), ui.self_intro.latest_intro_answer()
    """
    result = results.get_result()
    all_answers = results.list_answers()
    feedback_by_answer: dict[str, Feedback] = {f.answer_id: f for f in results.get_feedback()}
    topics = {q.question_id: q.topic for q in questions}
    # 문항마다 최근 시도 하나만 본문에 보여 주고, 이전 시도는 아래 "이전 시도 보기" 창으로 보낸다(동욱님 요청, 2026-12-09).
    answers, previous = split_attempts(all_answers, topics)
    selected = set(result.selected_answer_ids)
    # 이전 시도가 집계에 쓰이는 문항: 본문 카드 아래 줄에 COUNTED_ELSEWHERE_NOTE를 붙인다(재리뷰 1번, 3차 리뷰 3번).
    counted_questions = counted_previous_questions(previous, topics, selected)

    def card_marks(answer: ConfirmedAnswer) -> dict[str, str | None]:
        """입력: 본문 카드의 확정 답변 / 출력: {"status": count_status() 결과, "note": counted_elsewhere_note() 결과}."""
        return {"status": count_status(answer, topics, selected, in_previous_window=False),
                "note": counted_elsewhere_note(answer, topics, selected, counted_questions)}

    st.title("면접 결과")
    st.metric("완료한 기본 문항", f"{result.completed_questions} / {result.total_questions}")

    # 화면 순서(동욱님 요청, 2026-12-08): 답변별 기록(1분 자기소개 카드 → 나머지 답변) → 반복된 표현 → 재연습 안내·버튼
    st.subheader("답변별 기록")
    labels = answer_labels(answers, topics)  # answer_id → "Q01 - 꼬리질문 1" 등(꼬리질문 UUID 비노출)
    follow_up_texts = getattr(results, "follow_up_texts", lambda: {})()
    for answer in answers:
        if answer.question_id in follow_up_texts:
            labels[answer.answer_id] += " · " + follow_up_texts[answer.question_id]
    intro = self_intro_question(questions)
    intro_answer = None
    if not answers:
        st.info("확정한 답변이 없습니다.")
    elif intro is not None:
        intro_answer = latest_intro_answer(answers, intro.question_id)  # answers는 최근 시도만 담고 있다
        feedback = feedback_by_answer.get(intro_answer.answer_id) if intro_answer else None
        _render_intro_card(intro, intro_answer, feedback, clip_store, target_role,
                           **(card_marks(intro_answer) if intro_answer else {}))
    for answer in answers:
        if intro_answer is not None and answer.answer_id == intro_answer.answer_id:
            continue  # 위 1분 자기소개 카드에 이미 표시했다
        render_answer_card(answer, labels[answer.answer_id], **card_marks(answer),
                           feedback=feedback_by_answer.get(answer.answer_id), clip_store=clip_store)
    render_comparisons(results, result.retry_comparisons, all_answers)
    _render_previous_attempts(previous, topics, selected, feedback_by_answer, clip_store, follow_up_texts=follow_up_texts)

    st.subheader("여러 답변에서 반복된 표현")
    # 어디부터를 반복으로 볼지는 D 집계가 정한다. 화면은 받은 결과를 그대로 보여 준다(DDD: 규칙은 도메인 쪽).
    if result.repeated_phrases:
        st.table(
            [
                # 꼬리질문 UUID는 "Q02 - 꼬리질문 1"로 바꿔 보여 준다(phrase_question_labels)
                {"표현": p.phrase, "횟수": p.occurrences,
                 "문항": phrase_question_labels(p.question_ids, all_answers, topics)}
                for p in result.repeated_phrases
            ],
            alt="여러 답변의 원본 전사에서 반복된 표현과 나온 문항",
        )
    else:
        st.caption("반복된 표현이 없습니다.")

    if result.retry_question_id:
        st.info(f"다시 연습할 질문: {result.retry_question_id}")
    st.button("면접으로 돌아가기", key="res_back", icon=":material/arrow_back:", on_click=on_back)
