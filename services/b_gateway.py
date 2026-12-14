
"""B-D 연결 어댑터.

기존 core/session.py와 ui/ 파일은 수정하지 않는다.
B의 질문 생성·답변 코칭·평가 기능을 D의 InterviewSession에 연결한다.
"""

import os
from threading import Event, Lock, RLock

from core.session import InterviewSession, BASE_QUESTION_IDS
from services.retry_coaching import COACH_MODEL_TIMEOUT, Coach, PROMPT
from ui.models import (
    IssuedIds,
    Question,
    Feedback,
    SessionResult,
    RepeatedPhrase,
)

from services.questions import generate_questions
from services.coach import (
    assess_answer,
    coach_answer,
    generate_follow_up,
    to_feedback,
)


class BSessionGateway:
    """C 화면에서 사용할 B-D 통합 Gateway."""

    def __init__(self, evidence=None, phrases=(), api_key=None):
        self.evidence = evidence or []
        self.phrases = tuple(phrases)
        self.api_key = api_key

        self.session = None
        self.target_role = ""
        self.job_description = None

        self.questions = []
        self.question_data = {}

        self.slots = {}
        self.confirmed_answers = {}
        self.feedback = {}
        self.assessments = {}

        self.follow_up_questions = {}
        self.follow_up_slots = {}

        self.coach = None
        self.advice = {}
        self.advice_lock = Lock()
        self.advice_pending = {}
        self.session_lock = RLock()
        self.evaluations = {}
        self.evaluation_lock = Lock()

    # --------------------------------------------------
    # 세션 시작
    # --------------------------------------------------

    @staticmethod
    def _adapt_custom_question(item):
        """Map D's contract question dictionaries or shared Question objects."""
        if isinstance(item, Question):
            question_id = item.question_id
            topic = item.topic
            text = item.text
            evidence_ids = item.evidence_ids
        elif isinstance(item, dict):
            question_id = item.get("question_id")
            topic = item.get("topic")
            text = item.get("text")
            evidence_ids = item.get("evidence_ids", ())
        else:
            raise TypeError("맞춤 질문은 Question 또는 계약 형식 dict여야 합니다.")

        if (
            not isinstance(question_id, str)
            or question_id not in {f"Q{number:02d}" for number in range(4, 11)}
        ):
            raise ValueError("맞춤 질문 ID는 Q04~Q10이어야 합니다.")
        if not isinstance(topic, str) or not topic.strip():
            raise ValueError(f"{question_id}의 topic이 올바르지 않습니다.")
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"{question_id}의 text가 올바르지 않습니다.")
        if (
            not isinstance(evidence_ids, (list, tuple))
            or any(not isinstance(evidence_id, str) for evidence_id in evidence_ids)
        ):
            raise ValueError(f"{question_id}의 evidence_ids가 올바르지 않습니다.")

        return Question(
            question_id=question_id,
            topic=topic,
            text=text,
            evidence_ids=tuple(evidence_ids),
            follow_up_of=None,
        )

    def start_session(self, session_input, custom_questions=()):
        """새 면접 세션을 시작한다."""

        generated = generate_questions(
            job=session_input.target_role,
            evidence=self.evidence,
            job_posting=session_input.job_description or "",
        )

        from services.questions import make_question, normalize_evidence
        evidence = normalize_evidence(self.evidence)
        custom_ids = set()
        for item in custom_questions:
            q = self._adapt_custom_question(item)
            if q.question_id in custom_ids:
                raise ValueError(f"맞춤 질문 ID가 중복되었습니다: {q.question_id}")
            custom_ids.add(q.question_id)
            sources = [e for e in evidence if e["evidence_id"] in q.evidence_ids]
            question = make_question(q.question_id, q.topic, q.text, "경험을 구체적으로 설명한다.", sources)
            question["evidence_ids"] = list(q.evidence_ids)
            generated.append(question)
        self.target_role = session_input.target_role
        self.job_description = session_input.job_description

        self.session = InterviewSession(
            target_role=self.target_role,
            job_description=self.job_description,
        )

        self.questions = []
        self.question_data = {}

        for item in generated:
            question = Question(
                question_id=item["question_id"],
                topic=item["topic"],
                text=item["text"],
                evidence_ids=tuple(item["evidence_ids"]),
                follow_up_of=None,
            )

            self.questions.append(question)
            self.question_data[item["question_id"]] = item

        self.slots = {}
        self.confirmed_answers = {}
        self.feedback = {}
        self.assessments = {}
        self.follow_up_questions = {}
        self.follow_up_slots = {}

        self.coach = Coach(self.api_key or os.getenv("OPENAI_API_KEY"))
        self.advice = {}
        self.advice_lock = Lock()
        self.advice_pending = {}
        self.session_lock = RLock()
        self.evaluations = {}
        self.evaluation_lock = Lock()

        return self.session.session_id

    # --------------------------------------------------
    # 질문 제공
    # --------------------------------------------------

    def list_questions(self):
        """Q01~Q03 기본 질문을 반환한다."""
        with self.session_lock:
            return list(self.questions)

    def prepare_coaching(self, source):
        if self.session is None:
            raise RuntimeError("먼저 면접 세션을 시작해야 합니다.")

        with self.session_lock:
            records = self.session.records()
            if not any(a["base_answer_id"] == source and a["status"] == "completed" for a in records["attempts"]):
                raise ValueError("완료한 기본 답변을 선택하세요.")
            answer = self.confirmed_answers[source]
            text = self.question_data[answer.question_id]["text"]
        leader = False
        with self.advice_lock:
            if source in self.advice:
                prepared = self.advice[source]
                return prepared[1] if prepared else None
            waiter = self.advice_pending.get(source)
            if waiter is None:
                waiter = Event()
                self.advice_pending[source] = waiter
                leader = True
        if not leader:
            waiter.wait(timeout=COACH_MODEL_TIMEOUT + 5)
            with self.advice_lock:
                if source in self.advice:
                    prepared = self.advice[source]
                    return prepared[1] if prepared else None
            raise ValueError("코칭 준비가 완료되지 않았습니다. 다시 시도하세요.")
        succeeded = False
        prepared = None
        try:
            prepared = self.coach.prepare(text, answer)
            succeeded = True
        finally:
            with self.advice_lock:
                if succeeded and prepared is not None:
                    self.advice[source] = prepared
                self.advice_pending.pop(source, None)
                waiter.set()
        return prepared[1] if prepared else None

    def issue_ids(self, question_id, source_answer_id=None):
        """기본 질문 또는 꼬리질문의 답변 ID를 발급한다."""

        if self.session is None:
            raise RuntimeError("먼저 면접 세션을 시작해야 합니다.")

        goal = None
        if source_answer_id is not None:
            with self.session_lock:
                if not any(a.answer_id == source_answer_id and a.question_id == question_id for a in self.list_answers()):
                    raise ValueError("같은 문항의 완료 답변을 선택하세요.")
            goal = self.prepare_coaching(source_answer_id)

        with self.session_lock:
            if question_id in BASE_QUESTION_IDS:
                slot = self.session.start_attempt(question_id, goal)

            elif question_id in self.follow_up_slots:
                slot = self.follow_up_slots[question_id]

            else:
                raise ValueError("존재하지 않는 질문 ID입니다.")

            self.slots[slot.answer_id] = slot

        return IssuedIds(
            attempt_id=slot.attempt_id,
            answer_id=slot.answer_id,
            practice_goal=goal,
        )

    # --------------------------------------------------
    # 답변 저장 및 코칭
    # --------------------------------------------------

    def submit_answer(self, answer):
        """C가 확정한 답변을 D에 저장하고 B 평가를 수행한다."""

        if self.session is None:
            raise RuntimeError("먼저 면접 세션을 시작해야 합니다.")

        with self.session_lock:
            slot = self.slots.get(answer.answer_id)

            if slot is None:
                raise ValueError("발급된 답변 ID를 찾을 수 없습니다.")

            saved = self.session.submit_answer(
                slot,
                input_mode=answer.input_mode,
                raw_transcript=answer.raw_transcript,
                confirmed_text=answer.confirmed_text,
                clip_id=answer.clip_id,
                duration_seconds=answer.duration_seconds,
            )

            # 같은 answer_id의 재전송이면 중복 평가하지 않는다.
            if not saved:
                return False

            self.confirmed_answers[answer.answer_id] = answer

            question_data = self._get_question_data(answer.question_id)

            coaching = coach_answer(
                question_data,
                answer.confirmed_text,
            )

            assessment = assess_answer(
                question_data,
                answer.confirmed_text,
            )

            assessment["answer_id"] = answer.answer_id

            self.assessments[answer.answer_id] = assessment

            self.feedback[answer.answer_id] = to_feedback(
                answer_id=answer.answer_id,
                coaching=coaching,
                confirmed_text=answer.confirmed_text,
            )

            return True

    # --------------------------------------------------
    # 꼬리질문
    # --------------------------------------------------

    def next_follow_up(self, answer_id):
        """확정 답변에 대한 다음 꼬리질문을 반환한다."""

        if self.session is None:
            raise RuntimeError("먼저 면접 세션을 시작해야 합니다.")

        with self.session_lock:
            records = self.session.records()

            answer_record = next(
                (
                    item for item in records["answers"]
                    if item["answer_id"] == answer_id
                ),
                None,
            )

            if answer_record is None:
                raise ValueError("답변 기록을 찾을 수 없습니다.")

            attempt = next(
                (
                    item for item in records["attempts"]
                    if item["attempt_id"] == answer_record["attempt_id"]
                ),
                None,
            )

            if attempt is None:
                raise ValueError("면접 시도 기록을 찾을 수 없습니다.")

            # D가 이미 완료 처리한 경우 더 이상 질문하지 않는다.
            if attempt["status"] == "completed":
                return None

            followups_answered = attempt["followups_answered"]

            assessment = self.assessments.get(answer_id)

            if assessment is None:
                raise ValueError("답변 평가 결과가 없습니다.")

            # 첫 꼬리질문에 대한 답변이 충분하면 조기 완료한다.
            if followups_answered == 1 and assessment["is_sufficient"]:
                self.session.complete_if_sufficient(
                    answer_id,
                    assessment["reason"],
                )
                return None

            # 두 번째 꼬리질문 답변까지 끝났다면 D가 완료 처리한 상태다.
            if followups_answered >= 2:
                return None

            base_question = self._get_base_question(answer_record["question_id"])
            base_id = base_question["question_id"]

            # 이미 생성된 꼬리질문이 있다면 같은 질문을 재사용한다.
            if answer_id in self.follow_up_questions:
                return self.follow_up_questions[answer_id]

            answer = self.confirmed_answers[answer_id]

            follow_up_text = generate_follow_up(
                question=base_question,
                answer=answer.confirmed_text,
                follow_up_count=followups_answered,
            )

            slot = self.session.add_follow_up(
                parent_answer_id=answer_id,
                text=follow_up_text,
                evidence_ids=base_question.get("evidence_ids", []),
                is_sufficient=assessment["is_sufficient"],
                reason=assessment["reason"],
            )

            # D가 반환한 실제 슬롯을 그대로 보존한다.
            self.follow_up_slots[slot.question_id] = slot
            self.slots[slot.answer_id] = slot

            question = Question(
                question_id=slot.question_id,
                topic="꼬리질문",
                text=follow_up_text,
                evidence_ids=tuple(base_question.get("evidence_ids", [])),
                follow_up_of=base_id,
            )

            self.follow_up_questions[answer_id] = question

            return question

    def choose_follow_up(self, answer_id, choice):
        """사용자의 꼬리질문 건너뛰기/계속 선택을 D에 전달한다."""

        with self.session_lock:
            return self.session.choose_follow_up(
                parent_answer_id=answer_id,
                choice=choice,
            )

    def completion_reason(self, answer_id):
        """C 화면에 표시할 완료 사유를 반환한다."""

        with self.session_lock:
            records = self.session.records()

        answer = next(
            (
                item for item in records["answers"]
                if item["answer_id"] == answer_id
            ),
            None,
        )

        if answer is None:
            return None

        attempt = next(
            (
                item for item in records["attempts"]
                if item["attempt_id"] == answer["attempt_id"]
            ),
            None,
        )

        if attempt is None:
            return None

        if attempt["end_reason"] == "sufficient":
            for assessment in records["assessments"]:
                if assessment.get("answer_id") == answer_id and assessment.get("reason"):
                    return assessment["reason"]
            return "답변 내용이 충분하여 면접 문항을 완료했습니다."

        if attempt["end_reason"] == "followup_limit":
            return "최대 꼬리질문 횟수에 도달하여 문항을 완료했습니다."

        return None

    # --------------------------------------------------
    # 결과 제공
    # --------------------------------------------------

    def list_answers(self):
        with self.session_lock:
            return list(self.confirmed_answers.values())

    def get_feedback(self):
        with self.session_lock:
            merged = dict(self.feedback)
        with self.advice_lock:
            for aid, pair in self.advice.items():
                if pair:
                    merged[aid] = pair[0]
        return list(merged.values())

    def follow_up_texts(self):
        if self.session is None:
            return {}
        with self.session_lock:
            return {q["question_id"]: q["text"] for q in self.session.records()["questions"]}

    def evaluation_key(self, pair, goal):
        return (self.session.session_id, pair["previous_answer_id"], pair["current_answer_id"],
                goal["rubric_version"], self.coach.model, PROMPT)

    def evaluate(self, current_id):
        if self.session is None:
            raise RuntimeError("먼저 면접 세션을 시작해야 합니다.")

        with self.session_lock:
            pair = next((p for p in self.get_result().retry_comparisons
                         if p["current_answer_id"] == current_id and p.get("practice_goal")), None)
            if pair is None:
                raise ValueError("평가할 완료 시도 쌍이 없습니다.")
            goal = pair["practice_goal"]
            key = self.evaluation_key(pair, goal)
            with self.evaluation_lock:
                cached = self.evaluations.get(key)
                if cached and cached["status"] != "failed":
                    return cached
                self.evaluations[key] = {"status": "pending"}
            texts = {a.answer_id: a.confirmed_text for a in self.list_answers()}
        try:
            evaluation = self.coach.evaluate(self.question_data[pair["question_id"]]["text"], goal,
                                             texts[pair["previous_answer_id"]], texts[current_id])
            evaluation.update(model=self.coach.model, prompt_version=PROMPT, rubric_version=goal["rubric_version"])
        except ValueError as exc:
            evaluation = dict(status="failed", reason=str(exc))
        except Exception:
            evaluation = dict(status="failed", reason="평가 결과를 처리하지 못했습니다.")
        with self.evaluation_lock:
            self.evaluations[key] = evaluation
        return evaluation

    def get_result(self):
        with self.session_lock:
            result = self.session.get_result(
                phrases=self.phrases,
            )
            for pair in result.get("retry_comparisons", ()):
                goal = pair.get("practice_goal")
                if goal:
                    with self.evaluation_lock:
                        evaluation = self.evaluations.get(self.evaluation_key(pair, goal))
                    if evaluation:
                        pair["evaluation"] = evaluation

        repeated_phrases = tuple(
            RepeatedPhrase(
                phrase=item["phrase"],
                occurrences=item["occurrences"],
                question_ids=tuple(item["question_ids"]),
            )
            for item in result["repeated_phrases"]
        )

        return SessionResult(
            selected_answer_ids=tuple(result["selected_answer_ids"]),
            completed_questions=result["completed_questions"],
            total_questions=result["total_questions"],
            repeated_phrases=repeated_phrases,
            retry_question_id=result["retry_question_id"],
            retry_comparisons=tuple(result.get("retry_comparisons", ())),
        )

    # --------------------------------------------------
    # 내부 보조 함수
    # --------------------------------------------------

    def _get_question_data(self, question_id):
        """기본 질문 또는 꼬리질문의 원본 기본 질문 데이터를 찾는다."""

        if question_id in self.question_data:
            return self.question_data[question_id]

        records = self.session.records()

        follow_up = next(
            (
                item for item in records["questions"]
                if item["question_id"] == question_id
            ),
            None,
        )

        if follow_up is None:
            raise ValueError("질문 정보를 찾을 수 없습니다.")

        return self.question_data[follow_up["follow_up_of"]]

    def _get_base_question(self, question_id):
        """꼬리질문도 원래 기본 질문의 평가 기준을 사용한다."""

        if question_id in self.question_data:
            return self.question_data[question_id]

        records = self.session.records()

        follow_up = next(
            (
                item for item in records["questions"]
                if item["question_id"] == question_id
            ),
            None,
        )

        if follow_up is None:
            raise ValueError("기본 질문 정보를 찾을 수 없습니다.")

        return self.question_data[follow_up["follow_up_of"]]