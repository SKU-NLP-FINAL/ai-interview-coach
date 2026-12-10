"""Streamlit-side client. Only identifiers and server-issued questions are cached."""
from dataclasses import asdict
from time import sleep

import requests

from ui.models import ConfirmedAnswer, Feedback, IssuedIds, Question, RepeatedPhrase, SessionResult


class HttpSessionGateway:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.token = None
        self.material_id = None
        self.history_id = None
        self.attempts = {}
        self.slots = {}
        self.decisions = {}

    def request(self, method, path, **kwargs):
        if self.token:
            kwargs["headers"] = {"Authorization": "Bearer " + self.token}
        response = requests.request(method, self.base_url + path, timeout=kwargs.pop("timeout", 30), **kwargs)
        response.raise_for_status()
        return response

    def start_session(self, session_input, pdf_bytes=None):
        files = {"pdf": ("portfolio.pdf", pdf_bytes, "application/pdf")} if pdf_bytes is not None else None
        try:
            data = self.request("POST", "/sessions", data={**asdict(session_input), "material_id": self.material_id}, files=files, timeout=100).json()
        except requests.HTTPError as exc:
            if exc.response.status_code == 422:
                raise ValueError(str(exc.response.json()["detail"])) from exc
            raise
        self.history_id = None
        self.path = "/sessions/" + data["session_id"]
        self.questions = [Question(**q) for q in data["questions"]]
        self.attempts.clear()
        self.slots.clear()
        self.decisions.clear()
        return data["session_id"]

    def list_questions(self):
        return list(self.questions)

    def prepare_coaching(self, source):
        return self.request("POST", f"{self.path}/answers/{source}/practice-goal", timeout=65).json()

    def evaluate(self, current_id):
        if self.history_id:
            return self.request("POST", f"/history/{self.history_id}/comparisons/{current_id}/evaluation", timeout=65).json()
        return self.request("POST", f"{self.path}/retry-comparisons/{current_id}/evaluation", timeout=65).json()

    def issue_ids(self, question_id, source_answer_id=None):
        if question_id in self.slots:
            return self.slots[question_id]
        ids = IssuedIds(**self.request("POST", self.path + "/attempts", json={"question_id": question_id, "source_answer_id": source_answer_id}, timeout=65).json())
        self.attempts[ids.answer_id] = ids.attempt_id
        return ids

    def answer_path(self, aid):
        return f"{self.path}/attempts/{self.attempts[aid]}/answers/{aid}"

    def submit_answer(self, answer):
        body = answer.to_contract()
        body.pop("attempt_id")
        body.pop("answer_id")
        return self.request("PUT", self.answer_path(answer.answer_id), json=body).json()["saved"]

    def upload_audio(self, aid, data):
        self.request("PUT", f"{self.path}/audio/{aid}", files={"clip": ("recording.wav", data, "audio/wav")})

    def next_follow_up(self, answer_id):
        path = self.answer_path(answer_id) + "/assessment"
        for _ in range(30):
            response = self.request("POST", path)
            if response.status_code != 202:
                break
            sleep(1)
        else:
            raise TimeoutError("판단이 진행 중입니다. 잠시 뒤 다시 시도하세요.")
        decision = response.json()
        self.decisions[answer_id] = decision
        if decision["next_question"] is None:
            return None
        question = Question(**decision["next_question"])
        ids = IssuedIds(**decision["next_slot"])
        self.slots[question.question_id] = ids
        self.attempts[ids.answer_id] = ids.attempt_id
        return question

    def completion_reason(self, answer_id):
        decision = self.decisions[answer_id]
        return decision["reason"] if decision["end_reason"] == "sufficient" else None

    def choose_follow_up(self, answer_id, choice):
        path = f"{self.path}/attempts/{self.attempts[answer_id]}"
        self.request("PATCH", path, json={"status": "paused" if choice == "skip" else "active",
                                          "parent_answer_id": answer_id})

    def _result(self):
        return self.request("GET", self.path + "/result").json()

    def list_answers(self):
        return [ConfirmedAnswer(**a) for a in self._result()["answers"]]

    def get_feedback(self):
        return [Feedback(**f) for f in self._result()["feedback"]]

    def get_result(self):
        row = self._result()
        return SessionResult(tuple(row["selected_answer_ids"]), row["completed_questions"], row["total_questions"],
                             tuple(RepeatedPhrase(**p) for p in row["repeated_phrases"]), row["retry_question_id"],
                             tuple(row.get("retry_comparisons", ())))
