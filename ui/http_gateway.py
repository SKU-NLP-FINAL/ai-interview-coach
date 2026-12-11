"""Streamlit-side client. Only identifiers and server-issued questions are cached."""
from dataclasses import asdict
from time import sleep

import requests

from ui.models import ConfirmedAnswer, Feedback, IssuedIds, Question, RepeatedPhrase, SessionResult

DEFAULT_HTTP_TIMEOUT = 30
# 서버 모델 호출 상한(services/retry_coaching.py COACH_MODEL_TIMEOUT=35)보다 10초 여유를 둔다.
COACHING_HTTP_TIMEOUT = 45
# PDF 근거 추출·맞춤 질문 생성은 45초를 넘길 수 있어 회차 시작만 예외 상한을 둔다.
START_SESSION_HTTP_TIMEOUT = 100


class HttpSessionGateway:
    """진행 중 회차용 REST API 게이트웨이.

    입력: base_url(FastAPI 서버 주소) / 출력: SessionGateway 및 AudioUploader 프로토콜 구현.
    출처: docs/data-contract.md, README.md "로컬 REST API로 실행하기".
    """

    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")
        self.token = None
        self.material_id = None
        self.path = ""
        self.attempts = {}
        self.slots = {}
        self.decisions = {}

    def request(self, method, path, **kwargs):
        if self.token:
            kwargs["headers"] = {**(kwargs.get("headers") or {}), "Authorization": "Bearer " + self.token}
        response = requests.request(method, self.base_url + path, timeout=kwargs.pop("timeout", DEFAULT_HTTP_TIMEOUT), **kwargs)
        response.raise_for_status()
        return response

    def start_session(self, session_input, pdf_bytes=None):
        files = {"pdf": ("portfolio.pdf", pdf_bytes, "application/pdf")} if pdf_bytes is not None else None
        try:
            data = self.request("POST", "/sessions", data={**asdict(session_input), "material_id": self.material_id},
                                files=files, timeout=START_SESSION_HTTP_TIMEOUT).json()
        except requests.HTTPError as exc:
            if exc.response.status_code == 422:
                try:
                    detail = exc.response.json().get("detail")
                except ValueError:
                    detail = None
                raise ValueError(str(detail or "입력값을 확인하세요.")) from exc
            raise
        self.path = "/sessions/" + data["session_id"]
        self.evidence = data.get("evidence", [])
        self.uses_sample_questions = data.get("sample_mode", False)
        self.questions = [Question(**q) for q in data["questions"]]
        self.attempts.clear()
        self.slots.clear()
        self.decisions.clear()
        return data["session_id"]

    def list_questions(self):
        return list(self.questions)

    def prepare_coaching(self, source):
        return self.request("POST", f"{self.path}/answers/{source}/practice-goal", timeout=COACHING_HTTP_TIMEOUT).json()

    def evaluate(self, current_id):
        return self.request("POST", f"{self.path}/retry-comparisons/{current_id}/evaluation", timeout=COACHING_HTTP_TIMEOUT).json()

    def issue_ids(self, question_id, source_answer_id=None):
        if question_id in self.slots:
            return self.slots[question_id]
        ids = IssuedIds(**self.request("POST", self.path + "/attempts",
                                       json={"question_id": question_id, "source_answer_id": source_answer_id},
                                       timeout=COACHING_HTTP_TIMEOUT).json())
        self.attempts[ids.answer_id] = ids.attempt_id
        return ids

    def answer_path(self, aid):
        return f"{self.path}/attempts/{self.attempts[aid]}/answers/{aid}"

    def submit_answer(self, answer):
        body = answer.to_contract()
        body.pop("attempt_id")
        body.pop("answer_id")
        return self.request("PUT", self.answer_path(answer.answer_id), json=body).json()["saved"]

    def upload_audio(self, answer_id, data):
        self.request("PUT", f"{self.path}/audio/{answer_id}", files={"clip": ("recording.wav", data, "audio/wav")})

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
        decision = self.decisions.get(answer_id)
        if not decision:
            return None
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

    def follow_up_texts(self):
        return self._result().get("follow_up_texts", {})

    def get_result(self):
        row = self._result()
        return SessionResult(tuple(row["selected_answer_ids"]), row["completed_questions"], row["total_questions"],
                             tuple(RepeatedPhrase(**p) for p in row["repeated_phrases"]), row["retry_question_id"],
                             tuple(row.get("retry_comparisons", ())))


class HistoryResultProvider:
    """종료 회차 복습 화면용 RetryEvaluator 구현. 평가 요청만 /history 경로로 보낸다.

    입력: client(로그인된 HttpSessionGateway), history_id(종료된 회차 ID)
    출력: evaluate(current_id)가 /history/{history_id}/comparisons/{current_id}/evaluation 결과를 반환.
    출처: PR #11 리뷰(2026-12-11) 포트 분리(ISP/DIP), api/history.py evaluate_history.
    """

    def __init__(self, client: HttpSessionGateway, history_id: str):
        self.client = client
        self.history_id = history_id

    def evaluate(self, current_id: str) -> dict:
        """입력: current_id(최근 완료된 기본 답변 ID) / 출력: 평가 결과 JSON."""
        return self.client.request(
            "POST",
            f"/history/{self.history_id}/comparisons/{current_id}/evaluation",
            timeout=COACHING_HTTP_TIMEOUT,
        ).json()
