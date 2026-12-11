"""C 화면이 주고받는 도메인 값 객체.

출처:
- docs/data-contract.md "팀 공통 JSON v2.0" — 필드 이름과 의미를 그대로 따른다.
- 분담표(개발계획서 첨부) — C의 출력은 "음성 → 교정 가능한 전사 → 확정 답변 이벤트".

D(정현님)의 core/schemas.py가 생기면 이 모듈을 그 스키마로 교체한다.
화면 코드는 이 값 객체만 알고 저장 방식은 모른다(의존 역전).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, NotRequired, TypedDict

InputMode = Literal["voice", "text"]


@dataclass(frozen=True)
class SessionInput:
    """회차 시작 입력 (C → D).

    출처: data-contract.md "입력 C → D" 행.
    필드: target_role(str, 필수), job_description(str | None, 선택).
    생산: ui.intake.render_intake() / 소비: SessionStarter.start_session()
    """

    target_role: str
    job_description: str | None = None


@dataclass(frozen=True)
class IntakeSubmission:
    """입력 화면 제출 결과.

    출처: 개발계획서 1쪽 "1 자료 입력" — 텍스트형 PDF, 지원 직무(필수), 채용공고 주요 업무(선택).
    session_input: D로 보낼 SessionInput
    pdf_bytes: A(경철님) services/portfolio.py로 보낼 PDF 바이트, 올리지 않았으면 None
    생산: ui.intake.render_intake() / 소비: app.py
    """

    session_input: SessionInput
    pdf_bytes: bytes | None = None


@dataclass(frozen=True)
class Question:
    """면접 질문 한 개 (B → D → C).

    출처: data-contract.md "질문 B → D → C" 행 — question_id, topic, text, evidence_ids.
    follow_up_of: 꼬리질문이면 기본 질문의 question_id, 기본 질문이면 None.
        TODO(D·B 합의): 데이터 계약에 꼬리질문 필드가 아직 없다(분담표 "확정 답변 → 꼬리질문").
    소비: ui.interview.render_interview(), ui.answer_input.render_answer_input()
    """

    question_id: str
    topic: str
    text: str
    evidence_ids: tuple[str, ...] = ()
    follow_up_of: str | None = None


@dataclass(frozen=True)
class IssuedIds:
    """D가 발급한 시도·답변 식별자.

    출처: data-contract.md "답변 C → D" — "D가 발급한 식별자를 제출 시 재사용한다."
    생산: AnswerRecorder.issue_ids(question_id) / 소비: make_confirmed_answer()
    """

    attempt_id: str
    answer_id: str
    practice_goal: dict | None = None


@dataclass(frozen=True)
class ConfirmedAnswer:
    """사용자가 확정한 답변 한 건 (C → D).

    출처: data-contract.md "답변 C → D" 행의 7개 필드.
    - clip_id: 브라우저에서 클립을 찾는 문자열, 클립이 없으면 None.
    - duration_seconds: 초 단위.
    - raw_transcript: 원본 전사(반복 표현 집계용, 수정하지 않는다).
    - confirmed_text: 사용자가 교정한 확정문(코칭 인용 검증용).
    입력 경로:
    - input_mode: "voice" | "text". 분담표 "마이크 거부 시 텍스트 입력".
    생산: make_confirmed_answer() / 소비: AnswerRecorder.submit_answer()
    """

    question_id: str
    attempt_id: str
    answer_id: str
    clip_id: str | None
    duration_seconds: int
    raw_transcript: str
    confirmed_text: str
    input_mode: InputMode = "voice"

    def to_contract(self) -> dict[str, object]:
        """공통 JSON의 answers 항목 dict로 바꾼다.

        입력: 없음(self)
        출력: data-contract.md "답변 C → D"의 8개 키만 가진 dict (snake_case, JSON 직렬화 가능)
        """
        return {
            "question_id": self.question_id,
            "attempt_id": self.attempt_id,
            "answer_id": self.answer_id,
            "input_mode": self.input_mode,
            "clip_id": self.clip_id,
            "duration_seconds": self.duration_seconds,
            "raw_transcript": self.raw_transcript,
            "confirmed_text": self.confirmed_text,
        }


@dataclass(frozen=True)
class Feedback:
    """문항별 코칭 한 건 (B → D → C).

    출처: data-contract.md "피드백 B → D → C" — answer_id, quote, strength, improvement, retry_sentence.
    quote는 해당 confirmed_text의 연속 구절이다.
    retry_sentence: 재연습 문장(개발계획서 2쪽 "재연습 문장"). 계약상 근거가 부족하면 null → None.
    소비: ui.results.render_results(), ui.results._render_intro_card()
    """

    answer_id: str
    quote: str
    strength: str
    improvement: str
    retry_sentence: str | None = None


@dataclass(frozen=True)
class RepeatedPhrase:
    """여러 답변에 반복된 표현 (D → C).

    출처: data-contract.md "반복 표현 D → C" — phrase, occurrences, question_ids.
    소비: ui.results.render_results()
    """

    phrase: str
    occurrences: int
    question_ids: tuple[str, ...]


class PhraseChange(TypedDict):
    phrase: str
    previous_count: int
    current_count: int


class VoiceMetrics(TypedDict):
    previous_seconds: int
    current_seconds: int
    phrases: list[PhraseChange]


class RetryComparison(TypedDict):
    question_id: str
    previous_answer_id: str
    current_answer_id: str
    voice_metrics: VoiceMetrics | None
    practice_goal: NotRequired[dict]
    evaluation: NotRequired[dict]


@dataclass(frozen=True)
class SessionResult:
    """회차 집계 결과 (D → C).

    출처: data-contract.md "집계 D → C" — selected_answer_ids, completed_questions,
    total_questions, repeated_phrases, retry_question_id(없으면 None).
    소비: ui.results.render_results()
    """

    selected_answer_ids: tuple[str, ...]
    completed_questions: int
    total_questions: int
    repeated_phrases: tuple[RepeatedPhrase, ...] = field(default_factory=tuple)
    retry_question_id: str | None = None
    retry_comparisons: tuple[RetryComparison, ...] = ()


def make_confirmed_answer(
    *,
    question: Question,
    ids: IssuedIds,
    input_mode: InputMode,
    raw_transcript: str,
    confirmed_text: str,
    audio_seconds: float,
    clip_id: str | None,
) -> ConfirmedAnswer:
    """화면 입력값을 계약 형식의 확정 답변으로 조립한다(순수 함수, Streamlit 미사용).

    출처: data-contract.md "답변 C → D", 분담표 C "확정 답변 이벤트".
    입력:
        question: 답한 질문(Question) — question_id를 그대로 쓴다.
        ids: D가 발급한 IssuedIds — attempt_id, answer_id 재사용.
        input_mode: "voice"(녹음) 또는 "text"(마이크 거부 시 텍스트 입력).
        raw_transcript: 원본 전사. 텍스트 입력이면 입력문 그대로.
        confirmed_text: 사용자가 확정한 문장. 앞뒤 공백은 제거한다.
        audio_seconds: services.speech.Transcript.audio_seconds (텍스트 입력이면 0).
        clip_id: 녹음 클립 식별자, 텍스트 입력이면 None.
    출력: ConfirmedAnswer (duration_seconds는 반올림한 정수 초)
    TODO(D·B 합의): 텍스트 입력 시 raw_transcript·clip_id·duration 처리 방식을 계약에 적는다.
    """
    return ConfirmedAnswer(
        question_id=question.question_id,
        attempt_id=ids.attempt_id,
        answer_id=ids.answer_id,
        clip_id=clip_id if input_mode == "voice" else None,
        duration_seconds=max(0, round(audio_seconds)) if input_mode == "voice" else 0,
        raw_transcript=raw_transcript,
        confirmed_text=confirmed_text.strip(),
        input_mode=input_mode,
    )
