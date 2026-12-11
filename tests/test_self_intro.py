"""ui/self_intro.py 순수 함수와 1분 자기소개 결과 카드 테스트.

출처:
- 개발계획서 1쪽 "2 질문 준비"(1번은 1분 자기소개)
- 개발계획서 2쪽 "문항별 결과 예시"(문항·시간·직무, 잘한 점, 보완할 점, 재연습 문장), "측정 기준"(발화 속도)
- data-contract.md "결과 D → C"(selected_answer_ids), "피드백 B → D → C"(retry_sentence는 null 가능)
대상 함수: self_intro_question(questions) → Question | None,
          time_status(seconds) → (라벨, 색), latest_intro_answer(answers, intro_id) → ConfirmedAnswer | None,
          speech_rate(text, seconds) → int | None, ui.results._render_intro_card(...) → 화면
"""

from __future__ import annotations

import pytest
from streamlit.testing.v1 import AppTest

from ui.models import ConfirmedAnswer, InputMode, Question
from ui.self_intro import latest_intro_answer, self_intro_question, speech_rate, time_status

INTRO = Question("Q01", "1분 자기소개", "1분 동안 자신을 소개해 주세요.")
MOTIVE = Question("Q02", "지원 동기", "이 직무에 지원한 이유는 무엇인가요?")


def _answer(answer_id: str, question_id: str = "Q01", *, seconds: int = 58, mode: InputMode = "voice") -> ConfirmedAnswer:
    """테스트용 확정 답변을 만든다.

    입력: answer_id, question_id(기본 Q01), seconds(오디오 초), mode("voice" | "text")
    출력: ConfirmedAnswer(확정문은 두 문장, 텍스트면 clip_id None·길이 0)
    """
    return ConfirmedAnswer(
        question_id=question_id,
        attempt_id=f"T_{answer_id}",
        answer_id=answer_id,
        clip_id=None,
        duration_seconds=seconds if mode == "voice" else 0,
        raw_transcript="저는 일단 고객의 말을 먼저 듣습니다. 매장에서 일했습니다.",
        confirmed_text="저는 고객의 말을 먼저 듣습니다. 매장에서 일했습니다.",
        input_mode=mode,
    )


def test_self_intro_question_is_first_base_question():
    """self_intro_question: 입력 기본 질문 목록 → 출력 첫 항목. ID가 Q01이 아니어도 첫 항목을 고른다."""
    assert self_intro_question([INTRO, MOTIVE]) == INTRO
    renamed = Question("S-1", "1분 자기소개", "자기소개")
    assert self_intro_question([renamed, MOTIVE]) == renamed


def test_self_intro_question_empty_list_returns_none():
    """self_intro_question: 입력 빈 목록 → 출력 None."""
    assert self_intro_question([]) is None


@pytest.mark.parametrize(
    ("seconds", "label"),
    [(49, "짧음"), (50, "적정"), (60, "적정"), (70, "적정"), (71, "초과")],
)
def test_time_status_boundaries(seconds, label):
    """time_status: 입력 초 → 출력 (라벨, 색). 50~70초가 적정 범위의 경계다."""
    assert time_status(seconds)[0] == label


def test_latest_intro_answer_returns_most_recent():
    """latest_intro_answer: 입력 답변(제출 순서)·문항 ID → 출력 마지막 1분 자기소개 답변, 없으면 None.

    집계 여부는 보지 않는다(동욱님 결정 2026-12-09: 본문은 최근 시도, 집계된 이전 시도는 이전 시도 창).
    """
    first, retry, other = _answer("A1"), _answer("A2"), _answer("A3", "Q02")
    assert latest_intro_answer([first, retry, other], "Q01") == retry
    assert latest_intro_answer([other], "Q01") is None


def test_speech_rate():
    """speech_rate: 입력 확정문·초 → 출력 분당 글자 수(공백 제외), 0초(텍스트 답변)면 None."""
    assert speech_rate("가나다 라마", 30) == 10  # 5자 / 30초 → 분당 10자
    assert speech_rate("가나다", 0) is None


def _card_script(mode, with_feedback, retry_sentence):
    """AppTest.from_function용 스크립트: ui.results._render_intro_card()를 한 번 그린다.

    입력: mode("voice" | "text" | "none" — none이면 답변 없음), with_feedback(피드백 표시 여부), retry_sentence(str | None)
    출력: 없음(화면)
    """
    from ui.models import ConfirmedAnswer, Feedback, Question
    from ui.results import _render_intro_card

    question = Question("Q01", "1분 자기소개", "1분 동안 자신을 소개해 주세요.")
    answer = None
    if mode != "none":
        answer = ConfirmedAnswer("Q01", "T1", "A1", None, 58 if mode == "voice" else 0,
                                 "원본", "저는 고객의 말을 먼저 듣습니다. 매장에서 일했습니다.", mode)
    feedback = (Feedback("A1", "고객의 말을 먼저 듣습니다", "구체적입니다.", "직무를 먼저 말하세요.", retry_sentence)
                if with_feedback else None)
    _render_intro_card(question, answer, feedback, {}, "IT 기술영업")


def test_intro_card_shows_plan_fields_with_retry_sentence():
    """_render_intro_card: 음성 답변·피드백 입력 → 다른 답변 카드와 같은 형태(굵은 제목, "58초 · 음성 · …" 캡션)에
    1분 자기소개 정보(권장 시간 판정·발화 속도·직무), 잘한 점, 보완할 점, 재연습 문장."""
    at = AppTest.from_function(_card_script, args=("voice", True, "저는 고객의 요구를 푸는 지원자입니다.")).run()
    assert not at.exception
    assert not at.subheader and not at.get("badge")  # 별도 머리글·배지 없이 공통 카드 형태
    assert at.markdown[0].value == "**Q01 · 1분 자기소개**"
    caption = at.caption[0].value
    assert caption.startswith("58초 · 음성 · 권장 60초 대비 적정 · 분당 ") and caption.endswith("자 · IT 기술영업")
    texts = [m.value for m in at.markdown]
    assert not any("첫 문장" in t for t in texts)  # 첫 문장 표시는 제거(동욱님 요청, 2026-12-08)
    assert any(t.startswith("**잘한 점**") for t in texts)
    assert any(t.startswith("**보완할 점**") for t in texts)
    assert "**재연습 문장** “저는 고객의 요구를 푸는 지원자입니다.”" in texts


def test_intro_card_without_retry_sentence_or_feedback():
    """_render_intro_card: retry_sentence가 None이면 재연습 문장 생략, 피드백이 없으면 B 연결 안내."""
    at = AppTest.from_function(_card_script, args=("voice", True, None)).run()
    assert not any(m.value.startswith("**재연습 문장**") for m in at.markdown)

    at = AppTest.from_function(_card_script, args=("text", False, None)).run()
    assert at.caption[0].value == "0초 · 텍스트 · 권장 60초 · IT 기술영업"
    assert "코칭은 질문·코칭(B) 연결 후 표시됩니다." in [c.value for c in at.caption]


def test_intro_card_before_answer():
    """_render_intro_card: 답변 없음 입력 → '아직 답하지 않았습니다' 안내."""
    at = AppTest.from_function(_card_script, args=("none", False, None)).run()
    assert not at.exception
    assert at.markdown[0].value == "**Q01 · 1분 자기소개**"
    assert at.caption[0].value == "1분 자기소개를 아직 답하지 않았습니다."


@pytest.mark.parametrize(
    ("args", "kwargs", "expected"),
    [
        (("Q01", 0), {}, "Q01 - 기본 질문"),
        (("Q01", 1), {}, "Q01 - 꼬리질문 1"),
        (("Q03", 2), {"paused": True}, "Q03 - 꼬리질문 2 (보류)"),
        (("Q01", 1), {"completed": True}, "Q01 - 완료"),
    ],
)
def test_position_label(args, kwargs, expected):
    """ui.interview.position_label: 입력 질문 ID·꼬리질문 순번·보류/완료 → 출력 사이드바 위치 라벨."""
    from ui.interview import position_label

    assert position_label(*args, **kwargs) == expected


def test_answer_labels_number_follow_ups_per_attempt():
    """ui.results.answer_labels: 입력 확정 답변(제출 순서)·기본 질문 topic → 출력 answer_id별 표시 이름.

    꼬리질문 question_id가 UUID여도 같은 attempt_id의 순번으로 "Q01 - 꼬리질문 n"을 만들고,
    재연습(새 attempt)이면 순번을 1부터 다시 센다. 기본 답변이 없는 꼬리 답변은 "꼬리질문"만 보인다.
    """
    from ui.results import FOLLOW_UP_FALLBACK_LABEL, answer_labels

    def row(answer_id, question_id, attempt_id):
        """입력: answer_id, question_id, attempt_id / 출력: 텍스트 ConfirmedAnswer(나머지 필드는 고정값)."""
        return ConfirmedAnswer(question_id, attempt_id, answer_id, None, 0, "원본", "확정", "text")

    uuid_q = "3b5b421e-f12f-4603-91cc-1ebbe5ec1dae"
    answers = [
        row("A1", "Q01", "T1"), row("A2", uuid_q, "T1"), row("A3", "aaaaaaaa-0000-0000-0000-000000000000", "T1"),
        row("A4", "Q01", "T2"), row("A5", "bbbbbbbb-0000-0000-0000-000000000000", "T2"),
        row("A6", "cccccccc-0000-0000-0000-000000000000", "T9"),
    ]
    labels = answer_labels(answers, {"Q01": "1분 자기소개"})
    assert labels == {
        "A1": "Q01 · 1분 자기소개", "A2": "Q01 - 꼬리질문 1", "A3": "Q01 - 꼬리질문 2",
        "A4": "Q01 · 1분 자기소개", "A5": "Q01 - 꼬리질문 1",
        "A6": FOLLOW_UP_FALLBACK_LABEL,
    }
    assert not any("-0000-" in v or uuid_q in v for v in labels.values())
