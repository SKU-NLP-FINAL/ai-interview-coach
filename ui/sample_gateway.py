"""Streamlit adapter for D's session, using sample questions until B is connected."""
import json
import os

from services.portfolio_questions import generate_questions
from dataclasses import asdict
from pathlib import Path

from core.session import AnswerSlot, InterviewSession
from ui.models import ConfirmedAnswer, IssuedIds, Question, RepeatedPhrase, SessionResult

DEFAULT_SAMPLE_PATH = Path(__file__).resolve().parents[1] / "samples" / "session.json"


class SampleSessionGateway:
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
        return self.session.session_id

    def list_questions(self):
        return list(self.bases.values())

    def issue_ids(self, question_id):
        slot = (self.session.start_attempt(question_id) if question_id in self.bases
                else self.slots[question_id])
        return IssuedIds(slot.attempt_id, slot.answer_id)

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
        return []

    def get_result(self):
        result = self.session.get_result(self.phrases)
        return SessionResult(tuple(result["selected_answer_ids"]), result["completed_questions"],
                             result["total_questions"], tuple(RepeatedPhrase(p["phrase"], p["occurrences"],
                             tuple(p["question_ids"])) for p in result["repeated_phrases"]),
                             result["retry_question_id"],
                             tuple(result.get("retry_comparisons", ())))
