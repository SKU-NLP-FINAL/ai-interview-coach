"""Streamlit adapter for D's session, using sample questions until B is connected."""
import json
import os
from threading import Event, Lock, RLock
from services.retry_coaching import COACH_MODEL_TIMEOUT, Coach, PROMPT

from services.portfolio_questions import generate_questions
from dataclasses import asdict
from pathlib import Path

from core.session import AnswerSlot, InterviewSession
from ui.models import ConfirmedAnswer, IssuedIds, Question, RepeatedPhrase, SessionResult

DEFAULT_SAMPLE_PATH = Path(__file__).resolve().parents[1] / "samples" / "session.json"


class SampleSessionGateway:
    @property
    def uses_sample_questions(self) -> bool:
        """샘플 질문(samples/session.json)으로 진행 중인지 화면에 알리는 선택 속성.

        출처: PR #8 리뷰 1번(LeeJJang1님, 2026-12-10) "샘플 모드일 때만 꼬리질문 안내 표시".
            archive 브랜치에서 이 게이트웨이가 PDF 질문도 만들게 되어(start_session의 sample_mode),
            고정 True 대신 sample_mode를 따른다.
        입력: 없음. 출력: bool — start_session 전이거나 start_session(pdf_bytes=None)이면 True,
            PDF로 시작했으면 False.
        연관: app.py가 getattr(gateway, "uses_sample_questions", False)로 읽어
            ui.interview.render_interview(sample_notice: bool)에 넘긴다. 속성이 없는 구현(HTTP 등)은 False로 본다.
        """
        return getattr(self, "sample_mode", True)

    def __init__(self, sample_path=DEFAULT_SAMPLE_PATH, api_key=None):
        data = json.loads(Path(sample_path).read_text(encoding="utf-8"))
        self.bases = {q["question_id"]: Question(q["question_id"], q["topic"], q["text"],
                                                 tuple(q["evidence_ids"]))
                      for q in data["questions"] if q["follow_up_of"] is None}
        self.sample_bases = self.bases.copy()
        self.sample_evidence = data["evidence"]
        self.api_key = api_key
        self.phrases = [p["phrase"] for p in data["result"]["repeated_phrases"]]

    def start_session(self, session_input, pdf_bytes=None):
        self.bases = self.sample_bases.copy()
        self.sample_mode = pdf_bytes is None
        self.evidence = self.sample_evidence
        if pdf_bytes is not None:
            questions, self.evidence = generate_questions(pdf_bytes, session_input.target_role,
                                                         session_input.job_description,
                                                         self.api_key or os.getenv("OPENAI_API_KEY"))
            self.bases.update((q.question_id, q) for q in questions)
        self.session = InterviewSession(session_input.target_role, session_input.job_description)
        self.slots = {}
        self.coach = Coach(self.api_key or os.getenv("OPENAI_API_KEY"))
        self.advice = {}
        self.advice_lock = Lock()
        self.advice_pending = {}
        self.session_lock = RLock()
        self.evaluations = {}
        self.evaluation_lock = Lock()
        return self.session.session_id

    def list_questions(self):
        return list(self.bases.values())

    def prepare_coaching(self, source):
        with self.session_lock:
            records = self.session.records()
            if not any(a["base_answer_id"] == source and a["status"] == "completed" for a in records["attempts"]):
                raise ValueError("완료한 기본 답변을 선택하세요.")
            answer = next(a for a in self.list_answers() if a.answer_id == source)
            question_text = self.bases[answer.question_id].text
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
            prepared = self.coach.prepare(question_text, answer)
            succeeded = True
        finally:
            with self.advice_lock:
                if succeeded and prepared is not None:
                    self.advice[source] = prepared
                self.advice_pending.pop(source, None)
                waiter.set()
        return prepared[1] if prepared else None

    def issue_ids(self, question_id, source_answer_id=None):
        goal = None
        if source_answer_id is not None:
            with self.session_lock:
                if not any(a.answer_id == source_answer_id and a.question_id == question_id for a in self.list_answers()):
                    raise ValueError("같은 문항의 완료 답변을 선택하세요.")
            goal = self.prepare_coaching(source_answer_id)
        with self.session_lock:
            slot = (self.session.start_attempt(question_id, goal) if question_id in self.bases
                    else self.slots[question_id])
        return IssuedIds(slot.attempt_id, slot.answer_id, goal)

    def submit_answer(self, answer):
        fields = asdict(answer)
        slot = AnswerSlot(fields.pop("attempt_id"), fields.pop("question_id"), fields.pop("answer_id"))
        return self.session.submit_answer(slot, **fields)

    def list_answers(self):
        return [ConfirmedAnswer(**row) for row in self.session.records()["answers"]]

    def next_follow_up(self, answer_id):
        records = self.session.records()
        answer = next((a for a in records["answers"] if a["answer_id"] == answer_id), None)
        if answer is None:
            return None
        state = next(a for a in records["attempts"] if a["attempt_id"] == answer["attempt_id"])
        if state["status"] == "completed":
            return None
        base = next(a for a in records["answers"] if a["answer_id"] == state["base_answer_id"])
        index = int(base["answer_id"] != answer_id)
        # Fixed B fixtures exercise both outcomes without an API key.
        if self.sample_mode and index and base["question_id"] == "Q01":
            self.session.complete_if_sufficient(answer_id, "샘플 판단: 자기소개에서 맡은 역할과 행동을 설명했습니다.")
            return None
        prompt = ("그 경험에서 본인이 직접 맡은 일은 무엇인가요?",
                  "그 행동의 결과를 어떻게 확인했나요?")[index]
        topic = self.bases[base["question_id"]]
        slot = self.session.add_follow_up(answer_id, text=prompt, evidence_ids=topic.evidence_ids,
                                          is_sufficient=False, reason="샘플 모드에서 추가 설명을 연습합니다.")
        self.slots[slot.question_id] = slot
        return Question(slot.question_id, "꼬리질문", prompt, topic.evidence_ids, topic.question_id)

    def completion_reason(self, answer_id):
        for assessment in self.session.records()["assessments"]:
            if assessment["answer_id"] == answer_id and assessment["is_sufficient"]:
                return assessment["reason"]
        return None

    def choose_follow_up(self, answer_id, choice):
        self.session.choose_follow_up(answer_id, choice)

    def get_feedback(self):
        with self.advice_lock:
            return [pair[0] for pair in self.advice.values() if pair]

    def evaluation_key(self, pair, goal):
        return (self.session.session_id, pair["previous_answer_id"], pair["current_answer_id"],
                goal["rubric_version"], self.coach.model, PROMPT)

    def evaluate(self, current_id):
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
            evaluation = self.coach.evaluate(self.bases[pair["question_id"]].text, goal,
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
        result = self.session.get_result(self.phrases)
        for pair in result.get("retry_comparisons", ()):
            goal = pair.get("practice_goal")
            if goal:
                with self.evaluation_lock:
                    evaluation = self.evaluations.get(self.evaluation_key(pair, goal))
                if evaluation:
                    pair["evaluation"] = evaluation
        return SessionResult(tuple(result["selected_answer_ids"]), result["completed_questions"],
                             result["total_questions"], tuple(RepeatedPhrase(p["phrase"], p["occurrences"],
                             tuple(p["question_ids"])) for p in result["repeated_phrases"]),
                             result["retry_question_id"],
                             tuple(result.get("retry_comparisons", ())))
