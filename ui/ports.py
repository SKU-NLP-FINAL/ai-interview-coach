"""C 화면이 D(세션)와 통신하는 추상 포트.

출처:
- docs/data-contract.md 단계별 생산자·소비자 표
- 분담표 D "세션 진행·통합·평가" — 진행 상태, 확정 버튼 두 번 눌러도 같은 질문을 두 번 추가하지 않음

SOLID:
- 인터페이스 분리(I): 화면마다 필요한 메서드만 가진 작은 Protocol로 나눈다.
- 의존 역전(D): 화면은 이 Protocol에만 의존하고, app.py가 구현체를 골라 주입한다.
  지금은 ui.sample_gateway.SampleSessionGateway, D의 core/session.py가 나오면 그 구현으로 교체한다.
"""

from __future__ import annotations

from typing import Protocol

from ui.models import (
    ConfirmedAnswer,
    Feedback,
    IssuedIds,
    Question,
    SessionInput,
    SessionResult,
)


class SessionStarter(Protocol):
    """회차를 시작한다. 사용처: app.py(입력 화면 제출 직후)."""

    def start_session(self, session_input: SessionInput, pdf_bytes: bytes | None = None) -> str:
        """입력: SessionInput(session_id, target_role, job_description) / 출력: 없음."""
        ...


class QuestionProvider(Protocol):
    """질문을 제공한다. 사용처: ui.interview.render_interview()."""

    def completion_reason(self, answer_id: str) -> str | None: ...

    def choose_follow_up(self, answer_id: str, choice: str) -> None: ...

    def list_questions(self) -> list[Question]:
        """입력: 없음 / 출력: 기본 질문 10개(첫 항목은 1분 자기소개)."""
        ...

    def next_follow_up(self, answer_id: str) -> Question | None:
        """입력: 확정된 answer_id / 출력: 꼬리질문 Question, 없으면 None.

        출처: 분담표 B "확정 답변 → 꼬리질문".
        """
        ...


class AnswerRecorder(Protocol):
    """확정 답변을 받는다. 사용처: ui.answer_input.render_answer_input()."""

    def issue_ids(self, question_id: str, source_answer_id: str | None = None) -> IssuedIds:
        """입력: question_id / 출력: 새 IssuedIds(attempt_id, answer_id).

        출처: data-contract.md "같은 질문을 다시 녹화하면 question_id를 유지하고 새 attempt_id와 answer_id를 만든다."
        """
        ...

    def submit_answer(self, answer: ConfirmedAnswer) -> bool:
        """입력: ConfirmedAnswer / 출력: 새로 저장했으면 True, 이미 처리한 answer_id면 False.

        출처: data-contract.md "이미 처리한 answer_id가 다시 오면 중복 저장·과금을 방지한다."
        """
        ...


class ResultProvider(Protocol):
    """결과 화면용 데이터를 제공한다. 사용처: ui.results.render_results()."""

    def list_answers(self) -> list[ConfirmedAnswer]:
        """입력: 없음 / 출력: 저장된 확정 답변 목록(제출 순서)."""
        ...

    def evaluate(self, current_id: str) -> dict: ...

    def prepare_coaching(self, source: str) -> dict | None: ...

    def get_feedback(self) -> list[Feedback]:
        """입력: 없음 / 출력: 문항별 코칭 목록(B 연결 전에는 빈 목록일 수 있음)."""
        ...

    def get_result(self) -> SessionResult:
        """입력: 없음 / 출력: 회차 집계(data-contract.md "집계 D → C")."""
        ...


class SessionGateway(SessionStarter, QuestionProvider, AnswerRecorder, ResultProvider, Protocol):
    """네 포트를 모두 구현한 D 연동 구현체의 타입. 사용처: app.py(조립 루트)."""
