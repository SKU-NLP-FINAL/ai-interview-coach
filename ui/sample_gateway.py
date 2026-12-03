"""samples/session.json 기반 임시 D 연동 구현.

출처:
- README.md "각자 같은 샘플로 먼저 개발한 뒤 함수를 교체한다."
- 분담표 D 인수 조건 "API 키 없이 고정 응답으로 10문항과 중간 종료를 실행한다.
  확정 버튼을 두 번 눌러도 같은 질문을 두 번 추가하지 않는다."
- docs/data-contract.md "집계 D → C", "반복 표현 D → C" 규칙

D(정현님)의 core/session.py가 준비되면 app.py에서 이 클래스 대신 그 구현을 주입한다.
이 클래스는 ui.ports.SessionGateway의 모든 메서드를 구현한다(리스코프 치환).
인스턴스는 사용자별 st.session_state에 보관한다(모듈 전역 상태 금지).
"""

from __future__ import annotations

import json
from pathlib import Path

from ui.models import (
    ConfirmedAnswer,
    Feedback,
    IssuedIds,
    Question,
    RepeatedPhrase,
    SessionInput,
    SessionResult,
)

DEFAULT_SAMPLE_PATH = Path(__file__).resolve().parents[1] / "samples" / "session.json"

# TODO(D·B 합의): 꼬리질문은 B가 확정 답변을 보고 만든다. 합의 전까지 문항마다 고정 꼬리질문 1개.
FIXED_FOLLOW_UP_TEXT = "방금 답변한 경험에서 본인이 직접 한 행동을 하나만 더 구체적으로 말씀해 주세요."
FOLLOW_UP_SUFFIX = "-F1"
# 반복 표현으로 볼 최소 횟수. 집계 규칙이라 화면이 아니라 D 쪽(이 구현)에 둔다.
# TODO(D 합의): D의 core/session.py 집계 기준과 맞춘다.
MIN_REPEAT_OCCURRENCES = 2


class SampleSessionGateway:
    """고정 질문·메모리 저장으로 동작하는 SessionGateway 구현."""

    def __init__(self, sample_path: Path = DEFAULT_SAMPLE_PATH) -> None:
        """샘플 JSON을 읽어 질문·코칭·반복 표현 후보를 준비한다.

        입력: sample_path — 공통 JSON 경로(기본 samples/session.json)
        출력: 없음. 저장된 답변은 비어 있는 상태로 시작한다.
        """
        data = json.loads(Path(sample_path).read_text(encoding="utf-8"))
        self._questions = [
            Question(
                question_id=row["question_id"],
                topic=row["topic"],
                text=row["text"],
                evidence_ids=tuple(row.get("evidence_ids", ())),
            )
            for row in data["questions"]
        ]
        self._sample_feedback = [Feedback(**row) for row in data.get("feedback", [])]
        # 반복 표현 후보: 샘플이 정한 정확히 일치하는 문자열 기준(data-contract.md "반복 표현" 행).
        self._phrase_candidates = [
            row["phrase"] for row in data.get("result", {}).get("repeated_phrases", [])
        ]
        self._session: SessionInput | None = None
        self._answers: dict[str, ConfirmedAnswer] = {}
        self._issued = 0

    # --- SessionStarter -------------------------------------------------

    def start_session(self, session_input: SessionInput) -> None:
        """입력: SessionInput / 출력: 없음. 같은 인스턴스에서 새 회차를 시작하면 답변을 비운다."""
        self._session = session_input
        self._answers.clear()

    # --- QuestionProvider -----------------------------------------------

    def list_questions(self) -> list[Question]:
        """입력: 없음 / 출력: 샘플의 기본 질문 10개(복사본)."""
        return list(self._questions)

    def next_follow_up(self, answer_id: str) -> Question | None:
        """입력: answer_id / 출력: 기본 질문 답변이면 고정 꼬리질문, 꼬리질문 답변이거나 모르는 ID면 None."""
        answer = self._answers.get(answer_id)
        if answer is None or answer.question_id.endswith(FOLLOW_UP_SUFFIX):
            return None
        return Question(
            question_id=f"{answer.question_id}{FOLLOW_UP_SUFFIX}",
            topic="꼬리질문",
            text=FIXED_FOLLOW_UP_TEXT,
            follow_up_of=answer.question_id,
        )

    # --- AnswerRecorder -------------------------------------------------

    def issue_ids(self, question_id: str) -> IssuedIds:
        """입력: question_id / 출력: 호출할 때마다 새 IssuedIds(T01/A01, T02/A02 …)."""
        self._issued += 1
        return IssuedIds(attempt_id=f"T{self._issued:02d}", answer_id=f"A{self._issued:02d}")

    def submit_answer(self, answer: ConfirmedAnswer) -> bool:
        """입력: ConfirmedAnswer / 출력: 새로 저장하면 True, 이미 있는 answer_id면 False(중복 무시)."""
        if answer.answer_id in self._answers:
            return False
        self._answers[answer.answer_id] = answer
        return True

    # --- ResultProvider -------------------------------------------------

    def list_answers(self) -> list[ConfirmedAnswer]:
        """입력: 없음 / 출력: 저장된 확정 답변(제출 순서)."""
        return list(self._answers.values())

    def get_feedback(self) -> list[Feedback]:
        """저장된 답변에 맞는 샘플 코칭만 돌려준다(B 연결 전 임시 동작).

        출처: data-contract.md "코칭" 행 — quote는 해당 confirmed_text의 연속 구절이며,
              검증에 실패하면 성공한 코칭으로 저장하지 않는다.
        입력: 없음
        출력: answer_id가 같고 quote가 그 답변의 confirmed_text 안에 있는 Feedback 목록
        """
        return [
            item
            for item in self._sample_feedback
            if item.answer_id in self._answers
            and item.quote in self._answers[item.answer_id].confirmed_text
        ]

    def get_result(self) -> SessionResult:
        """회차 집계를 만든다.

        출처: data-contract.md "집계 D → C" — 한 질문에 답변이 여러 개면 최신 확정 답변 하나만 선택.
              "반복 표현 D → C" — 횟수는 선택된 raw_transcript에서 센다.
        입력: 없음
        출력: SessionResult. 꼬리질문 답변은 기본 10문항 완료 수에 넣지 않는다.
              반복 표현은 MIN_REPEAT_OCCURRENCES(2)회 이상인 것만 담는다.
        """
        latest: dict[str, ConfirmedAnswer] = {}
        for answer in self._answers.values():  # 제출 순서대로 덮어써 최신만 남긴다
            if not answer.question_id.endswith(FOLLOW_UP_SUFFIX):
                latest[answer.question_id] = answer
        selected = list(latest.values())

        phrases: list[RepeatedPhrase] = []
        for phrase in self._phrase_candidates:
            hits = [a for a in selected if phrase in a.raw_transcript]
            count = sum(a.raw_transcript.count(phrase) for a in hits)
            if count >= MIN_REPEAT_OCCURRENCES:
                phrases.append(
                    RepeatedPhrase(
                        phrase=phrase,
                        occurrences=count,
                        question_ids=tuple(a.question_id for a in hits),
                    )
                )

        return SessionResult(
            selected_answer_ids=tuple(a.answer_id for a in selected),
            completed_questions=len(selected),
            total_questions=len(self._questions),
            repeated_phrases=tuple(phrases),
            retry_question_id=None,  # TODO(D): 재연습 질문 선정은 D 집계에서 정한다.
        )
