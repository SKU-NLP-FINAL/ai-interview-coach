import json
import unittest
from pathlib import Path

from core.session import InterviewSession
from scripts.check_sample import validate


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.session = InterviewSession("기술영업")

    def submit(self, slot, mode="text"):
        return self.session.submit_answer(slot, input_mode=mode,
                                          raw_transcript="일단 듣고 일단 설명합니다.",
                                          confirmed_text="먼저 듣고 설명합니다.")

    def follow(self, slot):
        return self.session.add_follow_up(slot.answer_id, text="직접 맡은 일은 무엇인가요?",
                                          evidence_ids=["E01"], is_sufficient=False, reason="추가 설명이 필요합니다.")

    def finish(self, base):
        first = self.follow(base)
        self.submit(first)
        second = self.follow(first)
        self.submit(second)
        return second

    def test_completion_pause_resume_retry_and_contract(self):
        base = self.session.start_attempt("Q01")
        self.submit(base, "voice")
        last = self.finish(base)
        with self.assertRaises(ValueError):
            self.follow(last)
        result = self.session.get_result(["일단"])
        self.assertEqual(result["repeated_phrases"][0]["occurrences"], 2)

        retry = self.session.start_attempt("Q01")
        self.submit(retry)
        first = self.follow(retry)
        self.assertEqual(first, self.follow(retry))
        self.session.choose_follow_up(retry.answer_id, "skip")
        with self.assertRaises(ValueError):
            self.submit(first)
        self.assertEqual(self.session.get_result(["일단"]), result)
        fixture = Path(__file__).resolve().parents[1] / "samples/session.json"
        sample = json.loads(fixture.read_text(encoding="utf-8"))
        bases = [q for q in sample["questions"] if q["follow_up_of"] is None]
        sample.update(self.session.records(), result=result, feedback=[])
        sample["questions"] = bases + sample["questions"]
        validate(sample)

        self.assertEqual(first, self.session.choose_follow_up(retry.answer_id, "continue"))
        self.finish(retry)
        result = self.session.get_result(["일단"])
        self.assertEqual(result["selected_answer_ids"], [retry.answer_id])
        self.assertEqual(result["completed_questions"], 1)
        self.assertEqual(result["repeated_phrases"], [])

    def test_duplicate_confirmation_and_partial_progress(self):
        base = self.session.start_attempt("Q02")
        self.assertTrue(self.submit(base))
        self.assertFalse(self.submit(base))
        self.submit(self.follow(base))
        self.assertEqual(self.session.get_result()["completed_questions"], 0)
        self.assertEqual(len(self.session.records()["answers"]), 2)

    def test_voice_follow_up_and_replaced_attempt(self):
        base = self.session.start_attempt("Q01")
        self.submit(base)
        first = self.follow(base)
        retry = self.session.start_attempt("Q01")
        self.submit(retry)
        states = self.session.records()["attempts"]
        self.assertEqual([s["status"] for s in states], ["paused", "active"])
        with self.assertRaises(ValueError):
            self.submit(first)
        self.session.choose_follow_up(base.answer_id, "continue")
        self.submit(first, "voice")
        self.session.complete_if_sufficient(first.answer_id, "구체적인 사례를 설명함")
        self.assertEqual(self.session.records()["attempts"][1]["status"], "paused")
        self.assertEqual(self.session.get_result(["일단"])["repeated_phrases"], [
            dict(phrase="일단", occurrences=2, question_ids=[first.question_id])])

    def test_invalid_duration(self):
        base = self.session.start_attempt("Q01")
        with self.assertRaises(ValueError):
            self.session.submit_answer(base, input_mode="voice", raw_transcript="답변",
                                       confirmed_text="답변", duration_seconds="1")

    def test_ten_unique_completed_questions(self):
        for question_id in (f"Q{i:02}" for i in range(1, 11)):
            base = self.session.start_attempt(question_id)
            self.submit(base)
            self.finish(base)
        self.assertEqual(self.session.get_result()["completed_questions"], 10)
        self.assertEqual(len(self.session.records()["answers"]), 30)

    def test_compare_latest_two_completed_attempts_with_mixed_input(self):
        slots = []
        for mode in ("text", "voice", "text"):
            slot = self.session.start_attempt("Q02")
            slots.append(slot)
            self.submit(slot, mode)
            self.finish(slot)
        self.session.start_attempt("Q02")
        self.assertEqual(self.session.get_result()["retry_comparisons"], [
            dict(question_id="Q02", previous_answer_id=slots[1].answer_id,
                 current_answer_id=slots[2].answer_id, voice_metrics=None)])
