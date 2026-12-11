"""Interview state for one UI session. The caller retains the instance across reruns."""
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from uuid import uuid4


BASE_QUESTION_IDS = tuple(f"Q{i:02}" for i in range(1, 11))


@dataclass(frozen=True)
class AnswerSlot:
    attempt_id: str
    question_id: str
    answer_id: str


def compare_base_answers(previous, current, phrases):
    metrics = None
    if previous["input_mode"] == current["input_mode"] == "voice":
        changes = []
        for phrase in phrases:
            before = previous["raw_transcript"].count(phrase)
            after = current["raw_transcript"].count(phrase)
            if max(before, after) >= 2:
                changes.append(dict(phrase=phrase, previous_count=before, current_count=after))
        metrics = dict(previous_seconds=previous["duration_seconds"],
                       current_seconds=current["duration_seconds"], phrases=changes)
    return dict(question_id=current["question_id"], previous_answer_id=previous["answer_id"],
                current_answer_id=current["answer_id"], voice_metrics=metrics)


class InterviewSession:
    def __init__(self, target_role, job_description=None):
        if not target_role.strip():
            raise ValueError("지원 직무가 필요합니다.")
        self.session_id = str(uuid4())
        self.target_role = target_role
        self.job_description = job_description
        self._attempts = {}
        self._slots = {}
        self._answers = {}
        self._followups = {}
        self._parents = {}
        self._assessments = {}

    def _pause_other_attempts(self, base_id, keep=None):
        for tid, state in self._attempts.items():
            if tid == keep or state["status"] != "active":
                continue
            slot = self._slots[tid]
            base_answer = self._answers.get(state["base_answer_id"])
            question_id = base_answer["question_id"] if base_answer else slot.question_id
            if question_id == base_id:
                state.update(status="paused", end_reason="another_attempt_started")

    def start_attempt(self, question_id, practice_goal=None):
        if question_id not in BASE_QUESTION_IDS:
            raise ValueError("기본 문항 ID를 확인하세요.")
        self._pause_other_attempts(question_id)
        tid = str(uuid4())
        slot = AnswerSlot(tid, question_id, str(uuid4()))
        self._attempts[tid] = dict(attempt_id=tid, base_answer_id=slot.answer_id,
                                   status="active", followups_answered=0,
                                   end_reason=None, pending_question_id=None)
        if practice_goal:
            self._attempts[tid]["practice_goal"] = deepcopy(practice_goal)
        self._slots[tid] = slot
        return slot

    def submit_answer(self, slot, *, input_mode, raw_transcript, confirmed_text,
                      clip_id=None, duration_seconds=0):
        answer = dict(answer_id=slot.answer_id, attempt_id=slot.attempt_id,
                      question_id=slot.question_id, input_mode=input_mode, clip_id=clip_id,
                      duration_seconds=duration_seconds, raw_transcript=raw_transcript,
                      confirmed_text=confirmed_text)
        if slot.answer_id in self._answers:
            if self._answers[slot.answer_id] != answer:
                raise ValueError("이미 확정한 답변입니다.")
            return False
        state = self._attempts[slot.attempt_id]
        if self._slots[slot.attempt_id] != slot or state["status"] != "active":
            raise ValueError("현재 답변할 수 있는 문항을 확인하세요.")
        if not confirmed_text.strip() or not isinstance(raw_transcript, str):
            raise ValueError("원문과 확정문을 확인하세요.")
        if (input_mode not in ("voice", "text") or type(duration_seconds) not in (int, float)
                or duration_seconds < 0 or (isinstance(duration_seconds, float) and not isfinite(duration_seconds))):
            raise ValueError("답변 형식 또는 녹음 시간이 올바르지 않습니다.")
        if input_mode == "text" and (clip_id is not None or duration_seconds != 0):
            raise ValueError("텍스트 입력에는 녹음 정보가 없습니다.")
        if slot.answer_id != state["base_answer_id"]:
            parent_id = self._parents[slot.question_id]
            self._assessments[parent_id]["choice"] = "continue"
        self._answers[slot.answer_id] = answer
        if slot.answer_id != state["base_answer_id"]:
            state["pending_question_id"] = None
            state["followups_answered"] += 1
            if state["followups_answered"] == 2:
                state.update(status="completed", end_reason="followup_limit")
        return True

    def complete_if_sufficient(self, answer_id, reason):
        """Apply B's sufficient verdict before a second follow-up is issued."""
        answer = self._answers[answer_id]
        state = self._attempts[answer["attempt_id"]]
        if not reason.strip() or self._slots[answer["attempt_id"]].answer_id != answer_id:
            raise ValueError("현재 확정 답변의 판단 이유가 필요합니다.")
        if state["end_reason"] == "sufficient":
            return
        if state["status"] != "active" or state["followups_answered"] != 1:
            raise ValueError("첫 꼬리 답변 확정 직후에만 조기 완료할 수 있습니다.")
        self._assessments[answer_id] = dict(answer_id=answer_id, is_sufficient=True,
                                            reason=reason, choice=None)
        state.update(status="completed", end_reason="sufficient")

    def add_follow_up(self, parent_answer_id, *, text, evidence_ids, is_sufficient, reason):
        """Record B's decision and return the same reserved slot if the call is retried."""
        parent = self._answers[parent_answer_id]
        tid = parent["attempt_id"]
        previous = self._followups.get(parent_answer_id)
        if previous:
            return previous[1]
        state = self._attempts[tid]
        if state["status"] != "active" or self._slots[tid].answer_id != parent_answer_id:
            raise ValueError("현재 시도의 마지막 확정 답변만 이어갈 수 있습니다.")
        if is_sufficient and state["followups_answered"] == 1:
            raise ValueError("충분한 첫 꼬리 답변은 판단 이유와 함께 완료하세요.")
        if not text.strip() or type(is_sufficient) is not bool or (is_sufficient and not reason.strip()):
            raise ValueError("꼬리질문과 충분 여부 판단 근거를 확인하세요.")
        base = self._answers[state["base_answer_id"]]["question_id"]
        slot = AnswerSlot(tid, str(uuid4()), str(uuid4()))
        question = dict(question_id=slot.question_id, topic="꼬리질문", text=text,
                        evidence_ids=list(evidence_ids), follow_up_of=base,
                        parent_answer_id=parent_answer_id)
        self._parents[slot.question_id] = parent_answer_id
        self._followups[parent_answer_id] = question, slot
        self._assessments[parent_answer_id] = dict(answer_id=parent_answer_id,
                                                   is_sufficient=is_sufficient, reason=reason, choice=None)
        self._slots[tid] = slot
        state["pending_question_id"] = slot.question_id
        return slot

    def choose_follow_up(self, parent_answer_id, choice):
        question, slot = self._followups[parent_answer_id]
        state = self._attempts[slot.attempt_id]
        if state["pending_question_id"] != question["question_id"] or choice not in ("skip", "continue"):
            raise ValueError("대기 중인 꼬리질문과 선택을 확인하세요.")
        paused = choice == "skip"
        if not paused:
            self._pause_other_attempts(question["follow_up_of"], keep=slot.attempt_id)
        state.update(status="paused" if paused else "active",
                     end_reason="user_skipped" if paused else None)
        self._assessments[parent_answer_id]["choice"] = choice
        return slot

    def records(self):
        """Return the D-owned fields for assembling a v2 snapshot with A and B."""
        return deepcopy(dict(session_id=self.session_id, target_role=self.target_role,
                             job_description=self.job_description, answers=list(self._answers.values()),
                             attempts=[a for a in self._attempts.values()
                                       if a["base_answer_id"] in self._answers],
                             assessments=list(self._assessments.values()),
                             questions=[q for q, _ in self._followups.values()]))

    def get_result(self, phrases=(), retry_question_id=None):
        if retry_question_id is not None and retry_question_id not in BASE_QUESTION_IDS:
            raise ValueError("재연습 추천은 기본 문항을 지정하세요.")
        candidates = tuple(dict.fromkeys(p for p in phrases if p))
        selected = {}
        previous = {}
        for state in self._attempts.values():
            if state["status"] == "completed":
                answer = self._answers[state["base_answer_id"]]
                qid = answer["question_id"]
                if qid in selected:
                    previous[qid] = selected[qid]
                selected[qid] = answer
        selected_attempts = {a["attempt_id"] for a in selected.values()}
        voice_answers = [a for a in self._answers.values()
                         if a["attempt_id"] in selected_attempts and a["input_mode"] == "voice"]
        repeated = []
        for phrase in candidates:
            counts = {a["question_id"]: a["raw_transcript"].count(phrase) for a in voice_answers
                      if phrase in a["raw_transcript"]}
            occurrences = sum(counts.values())
            if occurrences >= 2:
                repeated.append(dict(phrase=phrase, occurrences=occurrences, question_ids=list(counts)))
        comparisons = []
        for qid in BASE_QUESTION_IDS:
            if qid in previous:
                current = selected[qid]
                pair = compare_base_answers(previous[qid], current, candidates)
                goal = self._attempts[current["attempt_id"]].get("practice_goal")
                if goal and goal["source_answer_id"] == pair["previous_answer_id"]:
                    pair["practice_goal"] = deepcopy(goal)
                comparisons.append(pair)
        return dict(selected_answer_ids=[a["answer_id"] for a in selected.values()],
                    completed_questions=len(selected), total_questions=len(BASE_QUESTION_IDS),
                    repeated_phrases=repeated, retry_question_id=retry_question_id,
                    retry_comparisons=comparisons)
