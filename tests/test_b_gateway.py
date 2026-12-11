
import unittest

from services.b_gateway import BSessionGateway
from ui.models import SessionInput, ConfirmedAnswer


class BGatewayTests(unittest.TestCase):

    def setUp(self):
        self.gateway = BSessionGateway(
            evidence=[
                {
                    "evidence_id": "E01",
                    "content": "고객 문의를 응대하고 해결 방법을 설명했다.",
                    "page": 1,
                }
            ]
        )

        self.gateway.start_session(
            SessionInput(target_role="IT 기술영업")
        )

    def submit_text(self, question, text):
        ids = self.gateway.issue_ids(question.question_id)

        answer = ConfirmedAnswer(
            question_id=question.question_id,
            attempt_id=ids.attempt_id,
            answer_id=ids.answer_id,
            clip_id=None,
            duration_seconds=0,
            raw_transcript=text,
            confirmed_text=text,
            input_mode="text",
        )

        self.assertTrue(self.gateway.submit_answer(answer))
        return ids.answer_id

    def test_only_three_base_questions(self):
        questions = self.gateway.list_questions()

        self.assertEqual(len(questions), 3)
        self.assertEqual(
            [q.question_id for q in questions],
            ["Q01", "Q02", "Q03"],
        )

    def test_first_follow_up_is_generated(self):
        question = self.gateway.list_questions()[0]

        answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대하고 해결 방법을 설명했습니다.",
        )

        follow_up = self.gateway.next_follow_up(answer_id)

        self.assertIsNotNone(follow_up)
        self.assertEqual(follow_up.topic, "꼬리질문")
        self.assertEqual(follow_up.follow_up_of, "Q01")

    def test_sufficient_first_follow_up_completes_attempt(self):
        question = self.gateway.list_questions()[0]

        base_answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대하고 해결 방법을 설명했습니다.",
        )

        follow_up = self.gateway.next_follow_up(base_answer_id)

        follow_up_answer_id = self.submit_text(
            follow_up,
            "저는 고객 요청을 분석하고 해결 방법을 직접 제안했습니다. "
            "이후 고객에게 처리 결과를 설명하고 확인까지 진행했습니다.",
        )

        next_question = self.gateway.next_follow_up(
            follow_up_answer_id
        )

        self.assertIsNone(next_question)

        reason = self.gateway.completion_reason(
            follow_up_answer_id
        )

        self.assertIsNotNone(reason)

    def test_insufficient_first_follow_up_allows_second(self):
        question = self.gateway.list_questions()[0]

        base_answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대했습니다.",
        )

        first_follow_up = self.gateway.next_follow_up(
            base_answer_id
        )

        first_follow_up_answer_id = self.submit_text(
            first_follow_up,
            "고객을 도왔습니다.",
        )

        second_follow_up = self.gateway.next_follow_up(
            first_follow_up_answer_id
        )

        self.assertIsNotNone(second_follow_up)

        second_answer_id = self.submit_text(
            second_follow_up,
            "저는 고객 요청을 분석하고 해결 방법을 직접 제안했습니다. "
            "이후 처리 결과를 설명하고 고객의 확인을 받았습니다.",
        )

        self.assertIsNone(
            self.gateway.next_follow_up(second_answer_id)
        )

    def test_feedback_is_created(self):
        question = self.gateway.list_questions()[0]

        answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대하고 해결 방법을 설명했습니다.",
        )

        feedback_list = self.gateway.get_feedback()

        self.assertEqual(len(feedback_list), 1)
        self.assertEqual(feedback_list[0].answer_id, answer_id)
        self.assertIn(
            feedback_list[0].quote,
            self.gateway.confirmed_answers[answer_id].confirmed_text,
        )

    def test_skip_pauses_attempt(self):
        question = self.gateway.list_questions()[0]

        answer_id = self.submit_text(
            question,
            "저는 고객 문의를 응대했습니다.",
        )

        follow_up = self.gateway.next_follow_up(answer_id)

        self.gateway.choose_follow_up(answer_id, "skip")

        records = self.gateway.session.records()

        self.assertEqual(records["attempts"][0]["status"], "paused")


if __name__ == "__main__":
    unittest.main()